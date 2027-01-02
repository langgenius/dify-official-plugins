import base64
import binascii
import http.client
import io
import ipaddress
import multiprocessing
import os
import socket
import ssl
import threading
import time
import zipfile
from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from urllib.parse import urljoin, urlparse

from defusedxml.ElementTree import iterparse as defused_iterparse
from defusedxml.common import DefusedXmlException

from dify_plugin import OAICompatLargeLanguageModel
from dify_plugin.entities import I18nObject
from dify_plugin.entities.model import (
    AIModelEntity,
    ModelFeature,
    ModelPropertyKey,
    ParameterRule,
    ParameterType,
)
from dify_plugin.entities.model.llm import LLMResult, LLMResultChunk
from dify_plugin.entities.model.message import (
    DocumentPromptMessageContent,
    PromptMessage,
    PromptMessageContentType,
    PromptMessageTool,
    UserPromptMessage,
)
from dify_plugin.errors.model import InvokeBadRequestError, InvokeConnectionError
from pypdf import PdfReader
from pypdf._configuration import apply_configuration

from models.common import (
    INTEGRATE_BASE_URL,
    check_model_in_catalog,
    fetch_catalog,
    is_integrate_endpoint,
    require_https_for_public_nvidia,
    strip_endpoint_url,
)

# Models whose official NVIDIA references verify that
# chat_template_kwargs.enable_thinking=false is accepted and disables
# reasoning (explicit false examples / "true or false" doc text). The
# Thinking toggle is only exposed for these — e.g. Step 5's schema states
# reasoning cannot be disabled and forbids enable_thinking=false.
MAX_DOCUMENT_BYTES = 10 * 1024 * 1024
MAX_DOCUMENT_TEXT_CHARS = 200_000
MAX_DOCX_XML_BYTES = 20 * 1024 * 1024
DOCUMENT_FETCH_TIMEOUT_SECONDS = 30
DOCUMENT_MAX_REDIRECTS = 3
# Per-stream decoded-output ceiling handed to pypdf (its defaults allow
# 75 MB per stream / 300 MB decode work — too loose for a 256 MB plugin
# container; inputs are already capped at 10 MB).
PDF_MAX_STREAM_OUTPUT_BYTES = 20_000_000
MAX_PDF_PAGES = 1000
# Per-read cap for document downloads: bounds how far past the absolute
# deadline a single blocking read can overrun (requests timeouts are
# per-read gaps, not wall-clock totals).
DOCUMENT_FETCH_READ_TIMEOUT_SECONDS = 5
# Shared, bounded resolver pool: a stalled getaddrinfo occupies one
# worker and cannot be cancelled once running. Admission is semaphored
# so at most one running resolution per worker is ever submitted —
# excess callers fail fast instead of queueing unboundedly behind
# stalled workers (accepted trade-off vs per-call threads).
_DNS_EXECUTOR = ThreadPoolExecutor(
    max_workers=4, thread_name_prefix="nvidia-doc-dns-resolution"
)
_DNS_SLOTS = threading.BoundedSemaphore(4)
# Shared, bounded fetch pool enforcing the hard wall-clock deadline:
# the caller waits at most DOCUMENT_FETCH_TIMEOUT_SECONDS for a result
# even if a worker is stuck in a blocking read. Admission semaphored
# the same way as DNS (fail fast when saturated, never queue unbounded).
_FETCH_EXECUTOR = ThreadPoolExecutor(
    max_workers=4, thread_name_prefix="nvidia-doc-fetch"
)
_FETCH_SLOTS = threading.BoundedSemaphore(4)
# PDF extraction runs on its own bounded pool so a single pathological
# page cannot exceed the extraction deadline on the caller thread.
_PDF_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix="nvidia-doc-pdf")
_PDF_SLOTS = threading.BoundedSemaphore(2)
PDF_EXTRACTION_TIMEOUT_SECONDS = 10


class _TextBudgetExceeded(Exception):
    """Internal control-flow signal: PDF visitor hit the text budget."""


_DOCX_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
DOCX_BODY_TAG = f"{{{_DOCX_NS}}}body"
DOCX_RUN_TAG = f"{{{_DOCX_NS}}}r"
DOCX_PARAGRAPH_TAG = f"{{{_DOCX_NS}}}p"
DOCX_TEXT_TAG = f"{{{_DOCX_NS}}}t"

THINKING_TOGGLE_MODELS = frozenset(
    {
        "nvidia/nemotron-3-ultra-550b-a55b",
        "nvidia/nemotron-3.5-super-vl-120b-a12b",
        "nvidia/nemotron-3.5-lightning-30b-a3b",
        "nvidia/nemotron-3.5-bolt-e4b",
    }
)


def _pdf_process_context():
    """Safest available isolation start method.

    forkserver/spawn avoid forking a multithreaded interpreter (the
    plugin process runs several pool threads; raw fork from that state
    is unsafe and now warned about by CPython). Raises if neither is
    available so the caller can fall back to the thread pool.
    """
    for method in ("forkserver", "spawn"):
        try:
            return multiprocessing.get_context(method)
        except (ValueError, RuntimeError):
            continue
    raise RuntimeError("no safe multiprocessing context available")


def _pdf_extract_child_entry(conn, raw: bytes, filename: str, max_pages: int) -> None:
    """Child-process entry for killable PDF extraction isolation."""
    try:
        text = NVIDIALargeLanguageModel([])._extract_pdf_text_once(
            raw, filename, max_pages
        )
        conn.send(("ok", text))
    except Exception as ex:  # noqa: BLE001 - report back to parent
        try:
            conn.send(("error", f"Could not read PDF document '{filename}': {ex}"))
        except Exception:  # noqa: BLE001 - parent is gone; nothing to do
            pass
    finally:
        conn.close()
        os._exit(0)


class NVIDIALargeLanguageModel(OAICompatLargeLanguageModel):
    """NVIDIA API Catalog LLM model.

    Predefined models ship in YAML; customizable models are validated
    against the live NVIDIA catalog (hard-fail with suggestions on the
    Build catalog, soft elsewhere) and their schema is enriched from
    catalog metadata when the catalog provides it.
    """

    def _prepare_credentials(self, credentials: dict) -> None:
        endpoint_url = strip_endpoint_url(credentials.get("endpoint_url"))
        credentials["endpoint_url"] = endpoint_url or INTEGRATE_BASE_URL
        if not credentials.get("mode"):
            credentials["mode"] = "chat"
        api_key = credentials.get("api_key")
        if isinstance(api_key, str):
            credentials["api_key"] = api_key.strip()

    def validate_credentials(self, model: str, credentials: dict) -> None:
        self._prepare_credentials(credentials)
        require_https_for_public_nvidia(credentials["endpoint_url"])
        check_model_in_catalog(
            model,
            credentials["endpoint_url"],
            api_key=credentials.get("api_key"),
            hard_fail=is_integrate_endpoint(credentials["endpoint_url"]),
        )
        super().validate_credentials(model, credentials)

    def _invoke(
        self,
        model: str,
        credentials: dict,
        prompt_messages: list[PromptMessage],
        model_parameters: dict,
        tools: list[PromptMessageTool] | None = None,
        stop: list[str] | None = None,
        stream: bool = True,
        user: str | None = None,
    ) -> LLMResult | Generator[LLMResultChunk, None, None]:
        self._prepare_credentials(credentials)
        # The SDK adapter only sends tool definitions when the credential
        # opts into tool-call mode (default: no_call, tools silently
        # dropped). Curated schemas advertise tool support, so enable it
        # whenever the caller actually passes tools.
        if (
            tools
            and credentials.get("mode") == "chat"
            and not credentials.get("function_calling_type")
        ):
            credentials["function_calling_type"] = "tool_call"

        # Settings "Thinking" toggle: when off, disable reasoning
        # server-side via chat_template_kwargs (the mechanism NVIDIA's
        # NIM serving accepts, per the Nemotron references) so no
        # reasoning output/tags are produced at all.
        params = dict(model_parameters or {})
        if params.pop("thinking", None) is False:
            template_kwargs = dict(params.get("chat_template_kwargs") or {})
            template_kwargs["enable_thinking"] = False
            params["chat_template_kwargs"] = template_kwargs

        # Completion mode sends prompt_messages[0].content verbatim as the
        # prompt string; structured document/media parts would fail
        # serialization there. Flatten user messages to text (documents
        # extracted, media rejected explicitly) instead of dropping them.
        if credentials.get("mode") == "completion":
            prompt_messages = [
                self._flatten_completion_message(m) for m in prompt_messages
            ]

        return super()._invoke(
            model,
            credentials,
            prompt_messages,
            params,
            tools,
            stop,
            stream,
            user,
        )

    def _convert_prompt_message_to_dict(
        self, message: PromptMessage, credentials: dict | None = None
    ) -> dict:
        # The SDK adapter converts only text/image/video parts and would
        # silently drop document/audio blocks (the model then reports it
        # cannot see the attachment). Handle those explicitly here:
        # documents are extracted to text (NVIDIA endpoints accept only
        # text/image/video parts, not raw files); audio is unsupported.
        if not isinstance(message, UserPromptMessage) or isinstance(
            message.content, str
        ):
            return super()._convert_prompt_message_to_dict(message, credentials)
        parts = message.content or []
        if not any(
            part.type
            in (PromptMessageContentType.DOCUMENT, PromptMessageContentType.AUDIO)
            for part in parts
        ):
            return super()._convert_prompt_message_to_dict(message, credentials)

        sub_messages: list[dict] = []
        for part in parts:
            if part.type == PromptMessageContentType.TEXT:
                sub_messages.append({"type": "text", "text": part.data})
            elif part.type == PromptMessageContentType.IMAGE:
                sub_messages.append(
                    {
                        "type": "image_url",
                        "image_url": {
                            "url": part.data,
                            "detail": part.detail.value,
                        },
                    }
                )
            elif part.type == PromptMessageContentType.VIDEO:
                sub_messages.append(
                    {"type": "video_url", "video_url": {"url": part.data}}
                )
            elif part.type == PromptMessageContentType.DOCUMENT:
                sub_messages.append(
                    {"type": "text", "text": self._document_to_text(part)}
                )
            elif part.type == PromptMessageContentType.AUDIO:
                raise InvokeBadRequestError(
                    "Audio attachments are not supported by the NVIDIA API "
                    "Catalog plugin; send a transcript or a document instead."
                )

        message_dict: dict = {"role": "user", "content": sub_messages}
        if message.name:
            message_dict["name"] = message.name
        return message_dict

    def _flatten_completion_message(self, message: PromptMessage) -> PromptMessage:
        if not isinstance(message, UserPromptMessage) or isinstance(
            message.content, str
        ):
            return message
        texts: list[str] = []
        for part in message.content or []:
            if part.type == PromptMessageContentType.TEXT:
                texts.append(part.data)
            elif part.type == PromptMessageContentType.DOCUMENT:
                texts.append(self._document_to_text(part))
            elif part.type == PromptMessageContentType.AUDIO:
                raise InvokeBadRequestError(
                    "Audio attachments are not supported by the NVIDIA API "
                    "Catalog plugin; send a transcript or a document instead."
                )
            elif part.type in (
                PromptMessageContentType.IMAGE,
                PromptMessageContentType.VIDEO,
            ):
                raise InvokeBadRequestError(
                    "Image/video attachments are not supported in completion "
                    "mode; switch the model mode to chat."
                )
        return UserPromptMessage(content="\n\n".join(texts))

    def _document_to_text(self, content: DocumentPromptMessageContent) -> str:
        raw = self._document_bytes(content)
        filename = content.filename or "document"
        mime_type = (content.mime_type or "").lower()

        # PDF header may be preceded by junk within the first 1024 bytes
        # (ISO 32000-1 §7.5.2), not only at offset 0.
        if mime_type == "application/pdf" or b"%PDF" in raw[:1024]:
            text = self._extract_pdf_text(raw, filename)
        elif mime_type.startswith("text/") or mime_type == "application/json":
            text = raw.decode("utf-8", errors="replace")
        elif (
            mime_type
            == "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        ):
            text = self._extract_docx_text(raw, filename)
        else:
            raise InvokeBadRequestError(
                f"Unsupported document type '{mime_type or content.format}' "
                f"for '{filename}'. Supported attachments: PDF, text, DOCX."
            )

        if len(text) > MAX_DOCUMENT_TEXT_CHARS:
            text = (
                text[:MAX_DOCUMENT_TEXT_CHARS] + "\n[... document text truncated ...]"
            )
        return f"[Document: {filename}]\n{text}"

    def _document_bytes(self, content: DocumentPromptMessageContent) -> bytes:
        filename = content.filename or "document"
        if content.base64_data:
            # Guard before decoding: an oversized payload must not be
            # materialized in memory first (container is 256 MB).
            if len(content.base64_data) > MAX_DOCUMENT_BYTES * 4 // 3 + 4:
                raise InvokeBadRequestError(
                    f"Attached document '{filename}' exceeds the "
                    f"{MAX_DOCUMENT_BYTES // (1024 * 1024)} MB limit."
                )
            try:
                raw = base64.b64decode(content.base64_data)
            except (binascii.Error, ValueError) as ex:
                raise InvokeBadRequestError(
                    f"Could not decode attached document '{filename}'."
                ) from ex
        elif content.url.startswith("data:"):
            header, _, payload = content.url.partition(",")
            if ";base64" in header and len(payload) > MAX_DOCUMENT_BYTES * 4 // 3 + 4:
                raise InvokeBadRequestError(
                    f"Attached document '{filename}' exceeds the "
                    f"{MAX_DOCUMENT_BYTES // (1024 * 1024)} MB limit."
                )
            if ";base64" in header:
                try:
                    raw = base64.b64decode(payload)
                except (binascii.Error, ValueError) as ex:
                    raise InvokeBadRequestError(
                        f"Could not decode attached document '{filename}'."
                    ) from ex
            else:
                # RFC 2397 non-base64 data: incremental percent-decode
                # that stops as soon as the byte cap is exceeded, so an
                # oversized payload is never fully materialized.
                decoded = bytearray()
                index = 0
                while index < len(payload):
                    char = payload[index]
                    if (
                        char == "%"
                        and index + 2 < len(payload)
                        and all(
                            c in "0123456789abcdefABCDEF"
                            for c in payload[index + 1 : index + 3]
                        )
                    ):
                        decoded.append(int(payload[index + 1 : index + 3], 16))
                        index += 3
                    else:
                        decoded.extend(char.encode("utf-8"))
                        index += 1
                    if len(decoded) > MAX_DOCUMENT_BYTES:
                        raise InvokeBadRequestError(
                            f"Attached document '{filename}' exceeds the "
                            f"{MAX_DOCUMENT_BYTES // (1024 * 1024)} MB limit."
                        )
                raw = bytes(decoded)
        elif content.url:
            raw = self._fetch_document_bytes(content.url, filename)
        else:
            raise InvokeBadRequestError(f"Attached document '{filename}' has no data.")

        if len(raw) > MAX_DOCUMENT_BYTES:
            raise InvokeBadRequestError(
                f"Attached document '{filename}' exceeds the "
                f"{MAX_DOCUMENT_BYTES // (1024 * 1024)} MB limit."
            )
        return raw

    def _fetch_document_bytes(self, url: str, filename: str) -> bytes:
        """Hard-deadline fetch via the shared bounded pool.

        The caller waits at most DOCUMENT_FETCH_TIMEOUT_SECONDS of
        wall-clock even if a worker is stuck in a blocking read;
        admission is semaphored so saturated pools fail fast instead
        of queueing unboundedly (stuck workers bounded at pool size).
        """
        if not _FETCH_SLOTS.acquire(blocking=False):
            raise InvokeConnectionError(
                f"Timed out downloading attached document '{filename}'."
            )
        holder: dict = {}
        future = _FETCH_EXECUTOR.submit(
            self._fetch_document_bytes_once, url, filename, holder
        )
        future.add_done_callback(lambda _f: _FETCH_SLOTS.release())
        try:
            return future.result(timeout=DOCUMENT_FETCH_TIMEOUT_SECONDS)
        except TimeoutError:
            # Interrupt the blocked connect/header/read so the worker
            # actually exits and frees its slot instead of lingering.
            # shutdown() wakes a recv blocked in another thread more
            # reliably than close() alone; the socket is registered
            # before connect, so every phase is reachable here.
            holder["cancelled"] = True
            sock = holder.get("socket")
            if sock is not None:
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                try:
                    sock.close()
                except Exception:  # noqa: BLE001 - best-effort interrupt
                    pass
            connection = holder.get("connection")
            if connection is not None:
                try:
                    connection.close()
                except Exception:  # noqa: BLE001 - best-effort interrupt
                    pass
            raise InvokeConnectionError(
                f"Timed out downloading attached document '{filename}'."
            ) from None

    def _open_document_connection(
        self, url: str, infos: list | None, deadline: float, holder: dict | None
    ) -> http.client.HTTPResponse:
        """Connect (to the already-validated addresses) and read headers.

        The socket is created and registered in holder BEFORE connect,
        so a caller-side timeout can shutdown+close it to interrupt a
        blocked connect, TLS handshake, slow-drip headers, or body
        read alike. Connecting to the validated sockaddr also avoids
        a second unvalidated DNS lookup (and its check/use gap).
        """
        parsed = urlparse(url)
        hostname = (parsed.hostname or "").rstrip(".")
        is_https = parsed.scheme == "https"
        port = parsed.port or (443 if is_https else 80)
        path = parsed.path or "/"
        if parsed.query:
            path += "?" + parsed.query
        candidates = infos or socket.getaddrinfo(hostname, port, 0, socket.SOCK_STREAM)
        last_error: OSError | None = None
        sock = None
        # Cap attempts and re-check the absolute deadline + caller
        # cancellation before EVERY candidate: a timed-out caller must
        # not leave the worker trying remaining addresses afterwards.
        for family, sock_type, proto, _canon, sockaddr in candidates[:4]:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or (holder or {}).get("cancelled"):
                raise TimeoutError("document fetch deadline exceeded")
            candidate = socket.socket(family, sock_type, proto)
            if holder is not None:
                holder["socket"] = candidate
            try:
                candidate.settimeout(min(5, remaining))
                candidate.connect(sockaddr)
            except OSError as ex:
                last_error = ex
                candidate.close()
                continue
            if (holder or {}).get("cancelled"):
                candidate.close()
                raise TimeoutError("document fetch cancelled")
            sock = candidate
            break
        if sock is None:
            raise last_error or OSError("connect failed")
        try:
            if is_https:
                # Register the wrapped socket BEFORE handshaking so a
                # caller timeout can shutdown() it mid-handshake too.
                sock = ssl.create_default_context().wrap_socket(
                    sock, server_hostname=hostname, do_handshake_on_connect=False
                )
                if holder is not None:
                    holder["socket"] = sock
                sock.settimeout(
                    min(
                        max(deadline - time.monotonic(), 0.01),
                        DOCUMENT_FETCH_READ_TIMEOUT_SECONDS,
                    )
                )
                sock.do_handshake()
            connection = http.client.HTTPConnection(hostname, port=port)
            connection.sock = sock
            if holder is not None:
                holder["connection"] = connection
            sock.settimeout(
                min(
                    max(deadline - time.monotonic(), 0.01),
                    DOCUMENT_FETCH_READ_TIMEOUT_SECONDS,
                )
            )
            connection.request(
                "GET", path, headers={"Accept": "*/*", "Connection": "close"}
            )
            return connection.getresponse()
        except BaseException:
            sock.close()
            raise

    def _fetch_document_bytes_once(
        self, url: str, filename: str, connection_holder: dict | None = None
    ) -> bytes:
        """Fetch a URL-backed document with SSRF-safe hop validation.

        Redirects are followed manually (max DOCUMENT_MAX_REDIRECTS);
        every hop URL — including the first — must resolve only to
        globally routable addresses. The deadline is enforced at DNS
        (bounded resolution) and between streamed chunks; a single read
        can overrun it by at most the per-read timeout. Errors never
        embed the URL (signed file URLs carry credentials).
        Deployments whose file URLs are internal should use Dify's
        base64 send format (the default), which needs no fetch at all.
        """
        deadline = time.monotonic() + DOCUMENT_FETCH_TIMEOUT_SECONDS
        current = url
        for _ in range(DOCUMENT_MAX_REDIRECTS + 1):
            infos = self._require_public_document_url(current, filename, deadline)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise InvokeConnectionError(
                    f"Timed out downloading attached document '{filename}'."
                )
            try:
                response = self._open_document_connection(
                    current, infos, deadline, connection_holder
                )
                try:
                    if response.status in (301, 302, 303, 307, 308):
                        location = response.getheader("Location")
                        if not location:
                            raise InvokeBadRequestError(
                                f"Attached document '{filename}' redirected "
                                "without a location."
                            )
                        current = urljoin(current, location)
                        continue
                    if response.status != 200:
                        raise InvokeConnectionError(
                            f"Failed to download attached document "
                            f"'{filename}' (status {response.status})."
                        )
                    chunks: list[bytes] = []
                    total = 0
                    while True:
                        # Deadline re-check per chunk: the hard bound is
                        # the caller's pool timeout (which closes this
                        # connection); this stops work promptly once
                        # streaming resumes past the deadline.
                        if time.monotonic() > deadline:
                            raise InvokeConnectionError(
                                f"Timed out downloading attached document '{filename}'."
                            )
                        chunk = response.read(8192)
                        if not chunk:
                            break
                        total += len(chunk)
                        if total > MAX_DOCUMENT_BYTES:
                            raise InvokeBadRequestError(
                                f"Attached document '{filename}' exceeds the "
                                f"{MAX_DOCUMENT_BYTES // (1024 * 1024)} MB limit."
                            )
                        chunks.append(chunk)
                    return b"".join(chunks)
                finally:
                    response.close()
            except (InvokeBadRequestError, InvokeConnectionError):
                raise
            except (http.client.HTTPException, OSError) as ex:
                # from None: transport exception text can embed the full
                # URL (signed-file credentials) in chained tracebacks.
                raise InvokeConnectionError(
                    f"Failed to download attached document '{filename}' "
                    f"({type(ex).__name__})."
                ) from None
        raise InvokeBadRequestError(
            f"Attached document '{filename}' redirected too many times."
        )

    def _require_public_document_url(
        self, url: str, filename: str, deadline: float
    ) -> list:
        parsed = urlparse(url)
        hostname = (parsed.hostname or "").rstrip(".")
        if parsed.scheme not in ("http", "https") or not hostname:
            raise InvokeBadRequestError(
                f"Invalid URL for attached document '{filename}'."
            )
        # Resolution itself is deadline-bounded via the shared bounded
        # pool: getaddrinfo can block arbitrarily and cannot be cancelled
        # once running, so at most _DNS_EXECUTOR workers can ever be
        # occupied by stalled resolutions over the process lifetime.
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise InvokeConnectionError(
                f"Timed out downloading attached document '{filename}'."
            )
        if not _DNS_SLOTS.acquire(blocking=False):
            raise InvokeConnectionError(
                f"Timed out downloading attached document '{filename}'."
            )
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        future = _DNS_EXECUTOR.submit(
            socket.getaddrinfo, hostname, port, 0, socket.SOCK_STREAM
        )
        # Slot is held until the worker actually finishes (running
        # getaddrinfo cannot be cancelled), bounding submissions.
        future.add_done_callback(lambda _f: _DNS_SLOTS.release())
        try:
            infos = future.result(timeout=remaining)
        except TimeoutError:
            raise InvokeConnectionError(
                f"Timed out downloading attached document '{filename}'."
            ) from None
        except (socket.gaierror, UnicodeError):
            raise InvokeConnectionError(
                f"Failed to resolve attached document '{filename}'."
            ) from None
        for info in infos:
            address = ipaddress.ip_address(info[4][0])
            if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
                address = address.ipv4_mapped
            if not address.is_global:
                raise InvokeBadRequestError(
                    f"Refusing to fetch attached document '{filename}' "
                    "from a non-public address."
                )
        return infos

    def _extract_pdf_text(self, raw: bytes, filename: str) -> str:
        """Killable isolation first, bounded thread pool as fallback.

        Primary path runs extraction in an isolated child process
        (forkserver/spawn — never raw fork from this multithreaded
        interpreter) that the caller terminates on timeout, genuinely
        stopping pathological parse work instead of abandoning a
        thread. If process creation is unavailable, falls back to the
        bounded thread pool with cooperative in-extraction budgets
        (visitor/page/time caps), where a timed-out worker may run to
        its natural end under those caps and its slot recovers on
        completion.
        """
        if not _PDF_SLOTS.acquire(blocking=False):
            raise InvokeBadRequestError(
                f"Timed out extracting text from PDF document '{filename}'."
            )
        slot_held = True
        try:
            try:
                return self._extract_pdf_via_process(raw, filename)
            except (OSError, RuntimeError, ValueError):
                pass  # process isolation unavailable: thread-pool fallback
            future = _PDF_EXECUTOR.submit(
                self._extract_pdf_text_once, raw, filename, MAX_PDF_PAGES
            )
            future.add_done_callback(lambda _f: _PDF_SLOTS.release())
            slot_held = False
            try:
                return future.result(timeout=PDF_EXTRACTION_TIMEOUT_SECONDS)
            except TimeoutError:
                raise InvokeBadRequestError(
                    f"Timed out extracting text from PDF document '{filename}'."
                ) from None
        finally:
            if slot_held:
                _PDF_SLOTS.release()

    def _extract_pdf_via_process(self, raw: bytes, filename: str) -> str:
        ctx = _pdf_process_context()
        parent_conn, child_conn = ctx.Pipe(duplex=False)
        proc = ctx.Process(
            target=_pdf_extract_child_entry,
            args=(child_conn, raw, filename, MAX_PDF_PAGES),
            daemon=True,
        )
        try:
            proc.start()
        except BaseException:
            parent_conn.close()
            child_conn.close()
            raise
        child_conn.close()
        try:
            if parent_conn.poll(PDF_EXTRACTION_TIMEOUT_SECONDS):
                try:
                    status, payload = parent_conn.recv()
                except (EOFError, OSError):
                    raise InvokeBadRequestError(
                        f"Could not read PDF document '{filename}'."
                    ) from None
                proc.join(timeout=2)
                if proc.is_alive():
                    proc.kill()
                    proc.join()
                if status == "ok":
                    return payload
                raise InvokeBadRequestError(payload)
            proc.terminate()
            proc.join(timeout=2)
            if proc.is_alive():
                proc.kill()
                proc.join()
            raise InvokeBadRequestError(
                f"Timed out extracting text from PDF document '{filename}'."
            )
        finally:
            parent_conn.close()
            if proc.is_alive():
                proc.kill()
                proc.join()

    def _extract_pdf_text_once(
        self, raw: bytes, filename: str, max_pages: int | None = None
    ) -> str:
        # Limits are passed explicitly because process-isolated execution
        # does not inherit monkeypatched/patchable module globals.
        effective_max_pages = MAX_PDF_PAGES if max_pages is None else max_pages
        try:
            # Bound pypdf's per-stream decode work (its defaults allow
            # 75 MB output per stream) to a container-safe budget.
            with apply_configuration(
                maximum_declared_stream_length=PDF_MAX_STREAM_OUTPUT_BYTES,
                array_based_stream_maximum_output_length=PDF_MAX_STREAM_OUTPUT_BYTES,
                jbig2_maximum_output_length=PDF_MAX_STREAM_OUTPUT_BYTES,
                lzw_maximum_output_length=PDF_MAX_STREAM_OUTPUT_BYTES,
                run_length_maximum_output_length=PDF_MAX_STREAM_OUTPUT_BYTES,
                zlib_maximum_output_length=PDF_MAX_STREAM_OUTPUT_BYTES,
                brotli_maximum_output_length=PDF_MAX_STREAM_OUTPUT_BYTES,
                ascii85_maximum_output_length=PDF_MAX_STREAM_OUTPUT_BYTES,
                image_maximum_buffer_size=PDF_MAX_STREAM_OUTPUT_BYTES,
                stream_decoding_work_maximum_length=PDF_MAX_STREAM_OUTPUT_BYTES,
                stream_parsing_work_maximum_count=500_000,
                page_tree_maximum_page_entries=10_000,
                xform_maximum_invocations_per_extraction=100,
            ):
                reader = PdfReader(io.BytesIO(raw))
                # Aggregate text budget enforced during extraction via
                # the visitor callback, so a single huge page cannot
                # materialize unbounded text before the cap check.
                pages: list[str] = []
                fragments: list[str] = []
                state = {"total": 0}

                def visitor(text, cm, tm, font_dict, font_size):
                    state["total"] += len(text)
                    if state["total"] > MAX_DOCUMENT_TEXT_CHARS:
                        raise _TextBudgetExceeded
                    if text.strip():
                        fragments.append(text)

                started = time.monotonic()
                truncated = False
                total_pages = len(reader.pages)
                for page_index, page in enumerate(reader.pages):
                    if time.monotonic() - started > PDF_EXTRACTION_TIMEOUT_SECONDS:
                        truncated = True
                        break
                    fragments.clear()
                    try:
                        page_text = page.extract_text(visitor_text=visitor) or ""
                    except _TextBudgetExceeded:
                        page_text = "".join(fragments)
                        truncated = True
                        if page_text.strip():
                            pages.append(page_text.strip())
                        break
                    if page_text.strip():
                        pages.append(page_text.strip())
                        if state["total"] > MAX_DOCUMENT_TEXT_CHARS:
                            truncated = True
                            break
                    if (
                        page_index + 1 >= effective_max_pages
                        and page_index + 1 < total_pages
                    ):
                        truncated = True
                        break
        except Exception as ex:  # noqa: BLE001 - surface as a clean bad request
            raise InvokeBadRequestError(
                f"Could not read PDF document '{filename}': {ex}"
            ) from ex
        text = "\n\n".join(pages)
        if not text:
            if truncated:
                return (
                    f"[Attached document '{filename}' extraction stopped "
                    "early (page or time limit) before any text was extracted.]"
                )
            return (
                f"[Attached document '{filename}' contains no extractable "
                "text (image-only PDF); it could not be read as text.]"
            )
        if truncated:
            text += "\n[... document truncated ...]"
        return text

    def _extract_docx_text(self, raw: bytes, filename: str) -> str:
        try:
            with zipfile.ZipFile(io.BytesIO(raw)) as archive:
                # Bound decompression before reading: entry metadata is
                # available without inflating the XML into memory.
                info = archive.getinfo("word/document.xml")
                if info.file_size > MAX_DOCX_XML_BYTES:
                    raise InvokeBadRequestError(
                        f"Attached document '{filename}' is too large to extract."
                    )
                xml = archive.read("word/document.xml")
        except InvokeBadRequestError:
            raise
        except Exception as ex:  # noqa: BLE001 - surface as a clean bad request
            raise InvokeBadRequestError(
                f"Could not read DOCX document '{filename}': {ex}"
            ) from ex

        # defusedxml rejects DOCTYPE/DTD/entities at parser level (any
        # padding or encoding), unlike a byte-prefix scan. Streaming
        # parse with periodic root.clear() bounds retained elements;
        # stop past the text cap.
        paragraphs: list[str] = []
        total = 0
        root = None
        body = None
        seen_paragraphs = 0
        current_parts: list[str] = []
        stack: list = []
        truncated = False
        try:
            for event, elem in defused_iterparse(
                io.BytesIO(xml), events=("start", "end"), forbid_dtd=True
            ):
                if event == "start":
                    if root is None:
                        root = elem
                    if elem.tag == DOCX_BODY_TAG:
                        body = elem
                    elif elem.tag == DOCX_PARAGRAPH_TAG:
                        current_parts = []
                    stack.append(elem)
                    continue
                parent = stack[-2] if len(stack) > 1 else None
                if stack:
                    stack.pop()
                if elem.tag == DOCX_TEXT_TAG:
                    # Capture text incrementally and free the node at
                    # once, so a single huge paragraph never retains its
                    # whole descendant subtree until w:p ends.
                    if elem.text:
                        # Clip to the remaining budget before appending,
                        # so one oversized w:t is never fully retained.
                        room = MAX_DOCUMENT_TEXT_CHARS - total
                        if len(elem.text) > room:
                            truncated = True
                            if room > 0:
                                current_parts.append(elem.text[:room])
                                total += room
                            joined = "".join(current_parts)
                            if joined.strip():
                                paragraphs.append(joined)
                            elem.clear()
                            if parent is not None:
                                with suppress(ValueError):
                                    parent.remove(elem)
                            break
                        current_parts.append(elem.text)
                        total += len(elem.text)
                    elem.clear()
                    if parent is not None:
                        with suppress(ValueError):
                            parent.remove(elem)
                    continue
                if elem.tag == DOCX_RUN_TAG:
                    # Run subtree already captured/detached via its w:t
                    # children; detach the empty run shell too.
                    elem.clear()
                    if parent is not None:
                        with suppress(ValueError):
                            parent.remove(elem)
                    continue
                if elem.tag == DOCX_PARAGRAPH_TAG:
                    text = "".join(current_parts)
                    current_parts = []
                    if text.strip():
                        paragraphs.append(text)
                    # Gathered: safe to free this paragraph subtree now.
                    elem.clear()
                    if parent is not None:
                        with suppress(ValueError):
                            parent.remove(elem)
                    if total > MAX_DOCUMENT_TEXT_CHARS:
                        truncated = True
                        break
                    seen_paragraphs += 1
                    # Paragraphs nest under w:body; clearing the document
                    # root would not free them. Clear the actual parent.
                    clear_target = body if body is not None else root
                    if seen_paragraphs % 200 == 0 and clear_target is not None:
                        clear_target.clear()
        except DefusedXmlException:
            raise InvokeBadRequestError(
                f"Attached document '{filename}' was refused: DTD/DOCTYPE "
                "declarations are not allowed inside DOCX XML."
            ) from None
        except Exception as ex:  # noqa: BLE001 - surface as a clean bad request
            raise InvokeBadRequestError(
                f"Could not read DOCX document '{filename}': {ex}"
            ) from ex
        result = "\n\n".join(paragraphs)
        if truncated:
            result += "\n[... document truncated ...]"
        return result

    def get_customizable_model_schema(
        self, model: str, credentials: dict
    ) -> AIModelEntity:
        prepared = dict(credentials)
        self._prepare_credentials(prepared)
        # The SDK schema builder int()-casts these form fields; empty or
        # non-integer values would crash it, so drop them and let the SDK
        # defaults apply.
        for field in ("context_size", "max_tokens_to_sample"):
            value = prepared.get(field)
            try:
                if value is None or int(str(value).strip()) <= 0:
                    prepared.pop(field, None)
            except (TypeError, ValueError):
                prepared.pop(field, None)

        # Enrich only from fields the live catalog actually provides; the
        # schema query may run without provider credentials, in which case
        # the public catalog is used and any failure degrades silently.
        # Fetch first so tool support can be reflected in the SDK schema
        # itself (function_calling_type drives its feature derivation).
        catalog = fetch_catalog(
            api_key=prepared.get("api_key"),
            endpoint_url=prepared["endpoint_url"],
        )
        entry = catalog.get(model) if catalog else None

        is_chat_mode = prepared.get("mode") == "chat"
        if (
            entry
            and is_chat_mode
            and entry.get("supports_tools") is True
            and not prepared.get("function_calling_type")
        ):
            prepared["function_calling_type"] = "tool_call"

        entity = super().get_customizable_model_schema(model, prepared)

        # Completion mode has no tool surface on the completions endpoint;
        # never advertise tool features there.
        if not is_chat_mode:
            entity.features = [
                feature
                for feature in (entity.features or [])
                if feature
                not in (
                    ModelFeature.TOOL_CALL,
                    ModelFeature.MULTI_TOOL_CALL,
                    ModelFeature.STREAM_TOOL_CALL,
                )
            ]

        if entry is None:
            return self._finalize_customizable_entity(entity)

        # Catalog context wins only when the user did not set one explicitly
        # (form contract: leave empty for the catalog/default value).
        user_context = str(credentials.get("context_size") or "").strip()
        context_window = entry.get("context_window")
        if not user_context and isinstance(context_window, int) and context_window > 0:
            entity.model_properties[ModelPropertyKey.CONTEXT_SIZE] = context_window

        features = list(entity.features or [])
        # The SDK adds STREAM_TOOL_CALL by default; only advertise tool
        # features when the catalog confirms tool support for this model.
        if entry.get("supports_tools") is not True:
            features = [
                feature
                for feature in features
                if feature
                not in (
                    ModelFeature.TOOL_CALL,
                    ModelFeature.MULTI_TOOL_CALL,
                    ModelFeature.STREAM_TOOL_CALL,
                )
            ]
        additions: list[ModelFeature] = []
        if is_chat_mode and entry.get("supports_tools") is True:
            additions.extend(
                [
                    ModelFeature.TOOL_CALL,
                    ModelFeature.MULTI_TOOL_CALL,
                    ModelFeature.STREAM_TOOL_CALL,
                ]
            )
        if entry.get("model_type") == "vlm":
            additions.append(ModelFeature.VISION)
        if entry.get("supports_structured_output") is True:
            additions.append(ModelFeature.STRUCTURED_OUTPUT)
        if entry.get("supports_thinking") is True:
            additions.append(ModelFeature.AGENT_THOUGHT)
        for feature in additions:
            if feature not in features:
                features.append(feature)
        entity.features = features
        return self._finalize_customizable_entity(entity)

    def _finalize_customizable_entity(self, entity: AIModelEntity) -> AIModelEntity:
        """Settings UX parity with predefined models.

        Sampling rules ship without preset defaults (parameters stay off
        unless the user enables them, so the model's own server defaults
        apply). The Thinking toggle is appended only for models verified
        to accept enable_thinking=false (see THINKING_TOGGLE_MODELS).
        """
        rules = list(entity.parameter_rules or [])
        for rule in rules:
            if rule.name in (
                "temperature",
                "top_p",
                "frequency_penalty",
                "presence_penalty",
                "max_tokens",
            ):
                rule.default = None
        if entity.model in THINKING_TOGGLE_MODELS and not any(
            rule.name == "thinking" for rule in rules
        ):
            rules.append(
                ParameterRule(
                    name="thinking",
                    label=I18nObject(en_us="Thinking", zh_hans="思考"),
                    type=ParameterType.BOOLEAN,
                    required=False,
                    default=True,
                    help=I18nObject(
                        en_us="Turn off to disable thinking/reasoning output.",
                        zh_hans="关闭后禁用思考/推理输出。",
                    ),
                )
            )
        entity.parameter_rules = rules
        return entity
