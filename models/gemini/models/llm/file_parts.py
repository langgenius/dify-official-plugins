import base64
import hashlib
import ipaddress
import os
import socket
import tempfile
import time
from collections.abc import Mapping
from contextlib import suppress
from dataclasses import dataclass
from enum import Enum
from typing import Any
from urllib.parse import urlparse

import requests
from dify_plugin.entities.model.message import (
    MultiModalPromptMessageContent,
    PromptMessageContentType,
)
from dify_plugin.errors.model import InvokeBadRequestError, InvokeError
from google import genai
from google.genai import types

from .model_schema import INLINE_FILE_PARAMETER_NAME
from .utils import (
    INLINE_AUDIO_MAX_BYTES,
    INLINE_DOCUMENT_MAX_BYTES,
    INLINE_IMAGE_MAX_BYTES,
    INLINE_MEDIA_REQUEST_MAX_BYTES,
    INLINE_OTHER_MAX_BYTES,
    INLINE_REQUEST_MAX_BYTES,
    INLINE_VIDEO_MAX_BYTES,
    FileCache,
    _is_generic_mime,
    normalize_document_mime_type,
)

FILE_DOWNLOAD_TIMEOUT_SECONDS = 60
FILE_UPLOAD_TIMEOUT_SECONDS = 300
GOOGLE_FILE_CACHE_TTL_SECONDS = 47 * 60 * 60
# Per-request HTTP timeouts for the Files API (ms). The generate_content
# client is created with a 900s timeout for Gemini 4, which would otherwise
# be inherited by files.get/files.delete and defeat the polling deadline.
FILES_GET_TIMEOUT_MS = 30_000
FILES_DELETE_TIMEOUT_MS = 5_000


def _file_state_name(file: Any) -> str | None:
    """Return the normalized Files API state name for a ``File``.

    ``file.state`` may be a ``FileState`` enum (``.name``), a plain string
    (deserialized/mocked responses) or absent. Comparisons are done in upper
    case so ``"active"``/``"failed"`` are treated consistently.
    """
    raw = getattr(file, "state", None)
    if isinstance(raw, str):
        return raw.upper()
    if raw is not None:
        name = getattr(raw, "name", None)
        return name.upper() if isinstance(name, str) else None
    return None


def _base64_decoded_size(encoded: str) -> int:
    """Exact decoded byte count of a base64 string without decoding it.

    Base64 ignores ASCII whitespace anywhere (including between padding ``=``
    characters, which the permissive decoder tolerates) and pads with trailing
    ``=``. The decoded length is ``(non-whitespace chars - padding) * 3 // 4``;
    this is exact for both padded and unpadded input, so a payload exactly at
    a limit is never falsely rejected and an oversized payload is never
    missed. Used to reject oversized uploads before :func:`base64.b64decode`
    materializes them.
    """
    compact = "".join(encoded.split())
    padding = 0
    if compact.endswith("=="):
        padding = 2
    elif compact.endswith("="):
        padding = 1
    return (len(compact) - padding) * 3 // 4


class GeminiFileMode(Enum):
    FILES_API = "files_api"
    INLINE = "inline"

    @classmethod
    def from_parameters(
        cls, model_parameters: Mapping[str, Any] | None
    ) -> "GeminiFileMode":
        if model_parameters and model_parameters.get(INLINE_FILE_PARAMETER_NAME, False):
            return cls.INLINE
        return cls.FILES_API


@dataclass(frozen=True)
class GeminiFilePayload:
    data: bytes
    mime_type: str


@dataclass(frozen=True)
class UploadedGeminiFile:
    uri: str
    mime_type: str


class GeminiFilePartFactory:
    """Build Gemini parts from Dify multimodal content.

    In FILES_API mode (the default) payloads are uploaded via the Gemini Files
    API and referenced by URI. In INLINE mode the bytes are embedded directly
    in the request; inline is a user choice to keep files out of Google's 48h
    storage, so oversized payloads fail with a clear error instead of silently
    switching mode.
    """

    def __init__(
        self,
        *,
        genai_client: genai.Client | None,
        file_server_url_prefix: str | None,
        cache: FileCache,
        mode: GeminiFileMode,
        api_key: str | None = None,
    ) -> None:
        self.genai_client = genai_client
        self.file_server_url_prefix = file_server_url_prefix
        self.cache = cache
        self.mode = mode
        self.api_key = api_key or ""
        # Running total of inline bytes emitted for the current request, used
        # to enforce the aggregate inline request cap (a single part within
        # limits can still exceed the total request budget).
        self._inline_bytes_used = 0
        # Whether the request already contains an image/audio part. The docs
        # cap inline requests containing images/audio at 20 MB total, so once
        # such a part is seen the accumulated bytes are checked against the
        # tighter media cap even for later document/video parts.
        self._media_inline_seen = False

    def build_part(
        self, message_content: MultiModalPromptMessageContent
    ) -> types.Part | None:
        payload = self.read_payload(message_content)
        if self.mode is GeminiFileMode.INLINE:
            return types.Part.from_bytes(data=payload.data, mime_type=payload.mime_type)

        uploaded_file = self.upload_payload(payload)
        return types.Part.from_uri(
            file_uri=uploaded_file.uri,
            mime_type=uploaded_file.mime_type,
        )

    def read_payload(
        self, message_content: MultiModalPromptMessageContent
    ) -> GeminiFilePayload:
        mime_type = self._resolve_mime_type(message_content)
        if mime_type is None:
            raise InvokeBadRequestError(
                "Unsupported or unrecognized file format: "
                f"type={message_content.type}, format={message_content.format!r}, "
                f"mime_type={message_content.mime_type!r}"
            )

        # Effective per-part cap for this payload. In inline mode it is the
        # per-modality limit (documents 50 MB, images/audio 20 MB, video/other
        # 100 MB); in Files API mode the global 100 MB cap applies (a plugin
        # resource guard — the API itself allows up to 2 GB per file).
        if self.mode is GeminiFileMode.INLINE:
            effective_limit = self._inline_limit_for(message_content, mime_type)
        else:
            effective_limit = INLINE_OTHER_MAX_BYTES

        if message_content.base64_data:
            # Reject oversized payloads before decoding: b64decode would
            # materialize the whole payload in memory first. The decoded size
            # is computed exactly (base64 ignores whitespace, so it is
            # excluded from the count; trailing '=' is padding), so a payload
            # exactly at the limit is never falsely rejected.
            decoded_size = _base64_decoded_size(message_content.base64_data)
            if decoded_size > effective_limit:
                raise self._inline_size_error(
                    message_content, decoded_size, effective_limit
                )
            data = base64.b64decode(message_content.base64_data)
        else:
            data = self._read_file_url(message_content, effective_limit)

        if not data:
            raise InvokeBadRequestError("Uploaded file is empty (0 bytes)")

        self._check_inline_limits(message_content, data, mime_type)
        return GeminiFilePayload(data=data, mime_type=mime_type)

    def _resolve_mime_type(
        self, message_content: MultiModalPromptMessageContent
    ) -> str | None:
        if message_content.type == PromptMessageContentType.DOCUMENT:
            return normalize_document_mime_type(
                message_content.format, message_content.mime_type
            )
        # Non-document content (image/audio/video): a usable MIME type wins;
        # generic MIME types ("" or application/octet-stream, case-insensitive)
        # are resolved through the extension via the OS registry
        # (normalize_document_mime_type already falls back to guess_type).
        if not _is_generic_mime(message_content.mime_type):
            return message_content.mime_type
        return normalize_document_mime_type(message_content.format, None)

    def _inline_size_error(
        self,
        message_content: MultiModalPromptMessageContent,
        size: int,
        limit: int,
    ) -> InvokeBadRequestError:
        if self.mode is GeminiFileMode.INLINE:
            return InvokeBadRequestError(
                f"File size ({size / 1024 / 1024:.1f} MB) exceeds the Gemini "
                f"inline limit ({limit / 1024 / 1024:.0f} MB) for "
                f"{message_content.format or message_content.mime_type or 'this file'}. "
                "Disable 'use_inline_file' to use the Files API."
            )
        return InvokeBadRequestError(
            f"File size ({size / 1024 / 1024:.1f} MB) exceeds the Gemini "
            f"upload limit ({limit / 1024 / 1024:.0f} MB) for "
            f"{message_content.format or message_content.mime_type or 'this file'}. "
            "Use smaller files."
        )

    def _check_inline_limits(
        self,
        message_content: MultiModalPromptMessageContent,
        data: bytes,
        mime_type: str | None,
    ) -> None:
        if self.mode is not GeminiFileMode.INLINE:
            return
        # Per-file limit for this part.
        limit = self._inline_limit_for(message_content, mime_type=mime_type)
        if len(data) > limit:
            raise self._inline_size_error(message_content, len(data), limit)
        # Aggregate limits over the request. The docs cap the *total* inline
        # request at 20 MB when images/audio are present, so once any image/
        # audio part is seen, the cumulative inline bytes must stay under the
        # tighter media cap; otherwise the general 100 MB aggregate applies.
        mime = (mime_type or "").lower()
        if mime.startswith("image/") or mime.startswith("audio/"):
            self._media_inline_seen = True
        if self._media_inline_seen:
            aggregate_limit = INLINE_MEDIA_REQUEST_MAX_BYTES
        else:
            aggregate_limit = INLINE_REQUEST_MAX_BYTES
        self._inline_bytes_used += len(data)
        if self._inline_bytes_used > aggregate_limit:
            raise InvokeBadRequestError(
                f"Combined inline file size ({self._inline_bytes_used / 1024 / 1024:.1f} MB) "
                f"exceeds the Gemini inline request limit "
                f"({aggregate_limit / 1024 / 1024:.0f} MB). "
                "Disable 'use_inline_file' to use the Files API."
            )

    @staticmethod
    def _inline_limit_for(
        message_content: MultiModalPromptMessageContent, mime_type: str | None
    ) -> int:
        mime = (mime_type or "").lower()
        if mime.startswith("image/"):
            return INLINE_IMAGE_MAX_BYTES
        if mime.startswith("audio/"):
            return INLINE_AUDIO_MAX_BYTES
        if mime.startswith("video/"):
            return INLINE_VIDEO_MAX_BYTES
        if mime == "application/pdf" or (
            message_content.type == PromptMessageContentType.DOCUMENT
        ):
            return INLINE_DOCUMENT_MAX_BYTES
        return INLINE_OTHER_MAX_BYTES

    def _read_file_url(
        self,
        message_content: MultiModalPromptMessageContent,
        limit_bytes: int,
    ) -> bytes:
        file_url = self._resolve_file_url(message_content)
        # SSRF guard. URLs under the operator-configured file-server prefix are
        # trusted (they point at Dify's own file server, often on a private
        # network); any other URL must resolve to a globally reachable address.
        if not self._is_trusted_file_server_url(file_url):
            parsed = urlparse(file_url)
            host = parsed.hostname
            if not host:
                raise ValueError(f"Invalid file URL (missing host): {file_url}")
            self._validate_download_host(host, file_url)
            # Only standard web ports for arbitrary external URLs.
            if parsed.port not in (None, 80, 443):
                raise ValueError(
                    f"Blocked SSRF target (non-standard port): {file_url}"
                )
        deadline = time.monotonic() + FILE_DOWNLOAD_TIMEOUT_SECONDS
        try:
            response = requests.get(
                file_url,
                timeout=FILE_DOWNLOAD_TIMEOUT_SECONDS,
                stream=True,
                allow_redirects=False,
            )
            try:
                # Redirects are deliberately not followed: consume_response
                # would read the 3xx body (empty/HTML) as the file. Reject
                # loudly so an upload legitimately behind a redirect fails
                # with a clear message instead of corrupting the payload.
                status_code = response.status_code
                if isinstance(status_code, int) and 300 <= status_code < 400:
                    raise ValueError(
                        f"Download returned HTTP {status_code} "
                        f"(redirects are not allowed): {file_url}"
                    )
                response.raise_for_status()
                return self._consume_response(response, file_url, deadline, limit_bytes)
            finally:
                with suppress(Exception):
                    response.close()
        except requests.exceptions.RequestException as exc:
            raise ValueError(f"Failed to fetch data from url {file_url}") from exc

    def _is_trusted_file_server_url(self, file_url: str) -> bool:
        """Whether ``file_url`` belongs to the operator-configured file server.

        The ``files_url`` credential is supplied by the Dify administrator and
        points to the platform's own file server, which commonly runs on a
        private network (Docker service name, 127.0.0.1, 172.x/10.x). Such URLs
        must not be rejected by the public-address SSRF guard. Exact origin
        matching is used (scheme + host + port), and the path must stay under
        the configured prefix (so ``.../files_leak`` is not treated as part of
        a ``.../files`` prefix).
        """
        prefix = self.file_server_url_prefix
        if not prefix:
            return False
        parsed_file = urlparse(file_url)
        parsed_prefix = urlparse(prefix)
        same_netloc = (
            parsed_file.scheme == parsed_prefix.scheme
            and parsed_file.hostname == parsed_prefix.hostname
            and parsed_file.port == parsed_prefix.port
        )
        if not same_netloc:
            return False
        prefix_path = parsed_prefix.path.rstrip("/")
        file_path = parsed_file.path
        path_ok = not prefix_path or file_path == prefix_path or file_path.startswith(
            prefix_path + "/"
        )
        return path_ok

    def _validate_download_host(self, host: str, file_url: str) -> None:
        """Reject non-global addresses to prevent SSRF.

        A deny-list of flags is not sufficient: CGNAT (100.64.0.0/10) is not
        ``is_private``/``is_reserved`` but is not globally reachable either, so
        a fail-closed ``is_global`` check is used. IPv4-mapped IPv6 addresses
        (``::ffff:127.0.0.1``) are unwrapped before inspection.
        """
        try:
            ipaddress.ip_address(host)
        except ValueError:
            # Hostname: resolve and validate each address.
            try:
                infos = socket.getaddrinfo(host, None)
            except OSError as exc:
                raise ValueError(f"Cannot resolve host {host}") from exc
            for info in infos:
                self._assert_public_ip(info[4][0], file_url)
            return
        self._assert_public_ip(host, file_url)

    @staticmethod
    def _assert_public_ip(ip_string: str, file_url: str) -> None:
        ip = ipaddress.ip_address(ip_string)
        if getattr(ip, "ipv4_mapped", None) is not None:
            ip = ip.ipv4_mapped
        # Fail-closed: reject anything that is not a global unicast address.
        # ``is_global`` alone still admits multicast and the NAT64 well-known
        # prefix (64:ff9b::/96), which the OS may translate to private ranges,
        # so those are rejected explicitly as well.
        if (
            not ip.is_global
            or ip.is_multicast
            or ip.is_reserved
            or (isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is None and int(ip) >> 96 == 0x0064FF9B)
        ):
            raise ValueError(f"Blocked SSRF target (non-global address): {file_url}")

    @staticmethod
    def _consume_response(
        response: Any, file_url: str, deadline: float, limit_bytes: int
    ) -> bytes:
        """Read a response body, capped by a monotonic deadline and byte limit.

        Prefers streaming via ``iter_content`` (production); falls back to
        ``.content`` for objects that only expose the full body (e.g. test
        mocks). A slow server that keeps the stream alive is bounded by the
        deadline rather than by the connect/read timeout alone.
        """
        try:
            chunks = bytearray()
            total = 0
            content_length = None
            headers = getattr(response, "headers", None)
            if isinstance(headers, Mapping):
                content_length = headers.get("content-length")
            if content_length is not None:
                try:
                    content_length = int(content_length)
                except (TypeError, ValueError):
                    content_length = None
                if content_length and content_length > limit_bytes:
                    raise InvokeError(
                        f"File from {file_url} exceeds the download limit "
                        f"({limit_bytes / 1024 / 1024:.0f} MB). "
                        "Upload the file directly or use a smaller file."
                    )
            iterator = response.iter_content(chunk_size=64 * 1024)
            for chunk in iterator:
                if time.monotonic() > deadline:
                    raise InvokeError(
                        f"Timed out downloading file from {file_url}"
                    )
                if not chunk:
                    continue
                total += len(chunk)
                if total > limit_bytes:
                    raise InvokeError(
                        f"File from {file_url} exceeds the download limit "
                        f"({limit_bytes / 1024 / 1024:.0f} MB). "
                        "Upload the file directly or use a smaller file."
                    )
                chunks.extend(chunk)
            return bytes(chunks)
        except (AttributeError, TypeError):
            # Response object without iter_content (e.g. test mocks).
            if time.monotonic() > deadline:
                raise InvokeError(f"Timed out downloading file from {file_url}")
            data = response.content or b""
            if len(data) > limit_bytes:
                raise InvokeError(
                    f"File from {file_url} exceeds the download limit "
                    f"({limit_bytes / 1024 / 1024:.0f} MB). "
                    "Upload the file directly or use a smaller file."
                )
            return data

    def upload_payload(self, payload: GeminiFilePayload) -> UploadedGeminiFile:
        if self.genai_client is None:
            raise ValueError("Gemini client is required to upload files.")

        cache_key = self._cache_key(payload)
        # Atomic-ish lookup: get() returns the value only when it is still
        # valid, so a single call avoids the exists()/get() race.
        cached = self.cache.get(cache_key)
        if cached:
            cached_uri, cached_mime_type = cached.split(";", maxsplit=1)
            return UploadedGeminiFile(uri=cached_uri, mime_type=cached_mime_type)

        temp_file_path = None
        file = None
        deadline = time.monotonic() + FILE_UPLOAD_TIMEOUT_SECONDS
        try:
            with tempfile.NamedTemporaryFile(delete=False) as temp_file:
                temp_file.write(payload.data)
                temp_file.flush()
                temp_file_path = temp_file.name

            file = self.genai_client.files.upload(
                file=temp_file_path,
                config=types.UploadFileConfig(
                    mime_type=payload.mime_type,
                    # The generate_content client may carry a 900s timeout on
                    # Gemini 4; bound the upload call itself to the deadline.
                    http_options=types.HttpOptions(
                        timeout=FILE_UPLOAD_TIMEOUT_SECONDS * 1000
                    ),
                ),
            )

            sleep_interval = 0.5
            while True:
                state_name = _file_state_name(file)
                if state_name == "ACTIVE":
                    # The file finished processing; never fail an operation
                    # that already succeeded (would leak the uploaded file).
                    break
                if state_name == "FAILED":
                    error_message = getattr(
                        getattr(file, "error", None), "message", None
                    ) or f"state={state_name}"
                    raise InvokeBadRequestError(
                        f"Gemini file processing failed: {error_message}"
                    )
                if time.monotonic() >= deadline:
                    raise InvokeError(
                        f"Timed out waiting for Gemini file to be processed "
                        f"(after {FILE_UPLOAD_TIMEOUT_SECONDS}s)"
                    )
                time.sleep(sleep_interval)
                sleep_interval = min(sleep_interval * 1.5, 5.0)
                remaining_ms = max(
                    int((deadline - time.monotonic()) * 1000), 1_000
                )
                file = self.genai_client.files.get(
                    name=file.name,
                    config=types.GetFileConfig(
                        http_options=types.HttpOptions(
                            timeout=min(remaining_ms, FILES_GET_TIMEOUT_MS)
                        )
                    ),
                )

            uploaded_file = UploadedGeminiFile(uri=file.uri, mime_type=file.mime_type)
            self.cache.setex(
                cache_key,
                GOOGLE_FILE_CACHE_TTL_SECONDS,
                f"{uploaded_file.uri};{uploaded_file.mime_type}",
            )
            return uploaded_file
        finally:
            if temp_file_path:
                with suppress(FileNotFoundError, PermissionError):
                    os.unlink(temp_file_path)
            if file is not None and _file_state_name(file) != "ACTIVE":
                # Best-effort cleanup so retries don't leak 48h-lingering files
                # (including files whose state came back as None/unknown).
                with suppress(Exception):
                    self.genai_client.files.delete(
                        name=file.name,
                        config=types.DeleteFileConfig(
                            http_options=types.HttpOptions(
                                timeout=FILES_DELETE_TIMEOUT_MS
                            )
                        ),
                    )

    def _resolve_file_url(self, message_content: MultiModalPromptMessageContent) -> str:
        file_url = message_content.url
        if not file_url:
            raise ValueError("File URL is missing in message content.")

        if file_url.startswith(("https://", "http://")):
            return file_url

        if self.file_server_url_prefix:
            prefix = self.file_server_url_prefix.rstrip("/")
            if "/files" in file_url:
                file_url = f"{prefix}/files{file_url.split('/files', maxsplit=1)[-1]}"
            else:
                file_url = f"{prefix}/{file_url.lstrip('/')}"

        if not file_url.startswith(("https://", "http://")):
            raise ValueError("Set FILES_URL env first! Or provide an absolute URL.")

        return file_url

    def _cache_key(self, payload: GeminiFilePayload) -> str:
        digest = hashlib.sha256()
        digest.update(payload.mime_type.encode("utf-8"))
        digest.update(b"\0")
        digest.update(payload.data)
        # Files API objects are isolated per Google project/API key. Fold the
        # credential into the key so two tenants uploading identical bytes do
        # not reuse each other's file URI (which would 403/404).
        api_key_digest = hashlib.sha256(self.api_key.encode("utf-8")).hexdigest()[:16]
        return f"gemini-file:{api_key_digest}:{digest.hexdigest()}"
