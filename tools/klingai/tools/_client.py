import base64
import json
import time
from typing import Any

import requests
from dify_plugin.errors.model import InvokeError

from tools.user_auth import (
    KLING_REGIONS,
    SignInRequired,
    UserAuthError,
    UserSignIn,
    get_region,
    resolve_auth_mode,
)

KLING_API_BASES = {key: region.api_base for key, region in KLING_REGIONS.items()}
POLL_INTERVAL_SECONDS = 5
MAX_POLL_ATTEMPTS = 120

_MCP_PROTOCOL_VERSION = "2025-03-26"
_MCP_CLIENT_INFO = {"name": "klingai-dify-plugin", "version": "0.0.2"}
_MCP_PENDING_STATUSES = frozenset({"submitted", "pending", "queuing", "queueing", "processing", "running"})
_MCP_SUCCESS_STATUSES = frozenset({"succeed", "succeeded", "success", "completed", "partial_completed"})
_LEGACY_OPENAPI_MODELS = frozenset(
    {
        "auto",
        "kling-v2-6",
        "kling-v2-5-turbo",
        "kling-v2-1",
        "kling-v2-1-master",
        "kling-v1-6",
        "kling-v2",
        "kling-v1-5",
        "kling-v1",
    }
)


def api_base(credentials: dict[str, Any]) -> str:
    return get_region(credentials).api_base


def _redact_secret(text: str, *secrets: str) -> str:
    redacted = text
    for secret in secrets:
        if secret and len(secret) >= 4:
            redacted = redacted.replace(secret, "[REDACTED]")
    return redacted


def encode_file_base64(file_param: Any) -> str:
    """Encode a Dify file input to raw Base64 (without a data: URI prefix)."""
    blob = getattr(file_param, "blob", None)
    if not blob:
        raise InvokeError("Uploaded image file has no readable binary content.")
    return base64.b64encode(blob).decode("ascii")


def request_json(
    method: str,
    url: str,
    api_key: str,
    body: dict[str, Any] | None = None,
    timeout: int = 60,
) -> dict[str, Any]:
    """Execute one Kling OpenAPI REST request with redacted error reporting."""
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    try:
        response = requests.request(method, url, headers=headers, json=body, timeout=timeout)
    except requests.RequestException as exc:
        raise InvokeError(f"Kling AI network request failed: {type(exc).__name__}") from exc

    try:
        payload = response.json()
    except ValueError:
        payload = None

    if response.status_code == 401:
        raise InvokeError("Kling AI rejected the API key.")
    if not response.ok or not isinstance(payload, dict):
        detail = payload.get("message") if isinstance(payload, dict) else None
        msg = _redact_secret(str(detail or f"Kling AI request failed with status {response.status_code}"), api_key)
        raise InvokeError(msg[:400])

    if payload.get("code") not in (None, 0):
        msg = _redact_secret(str(payload.get("message") or f"Kling AI error code {payload.get('code')}"), api_key)
        raise InvokeError(msg[:400])
    return payload


def submit_and_poll(
    credentials: dict[str, Any],
    endpoint: str,
    body: dict[str, Any],
    result_key: str,
    poll_interval: int = POLL_INTERVAL_SECONDS,
    max_attempts: int = MAX_POLL_ATTEMPTS,
) -> tuple[bytes, str]:
    """Submit a Kling OpenAPI async task, poll until completion, and download the primary media URL."""
    api_key = str(credentials.get("kling_api_key") or "").strip()
    if not api_key:
        raise InvokeError("Kling AI API Key is required.")

    base = api_base(credentials)
    created = request_json("POST", f"{base}/{endpoint}", api_key, body=body)
    task_id = (created.get("data") or {}).get("task_id")
    if not task_id:
        raise InvokeError("Kling AI response did not include a task_id.")

    poll_url = f"{base}/{endpoint}/{task_id}"
    for _ in range(max_attempts):
        state = request_json("GET", poll_url, api_key)
        task = state.get("data") or {}
        status = str(task.get("task_status") or "").lower()
        if status == "failed":
            raise InvokeError(_redact_secret(str(task.get("task_status_msg") or "Kling AI generation failed."), api_key)[:400])
        if status == "succeed":
            items = (task.get("task_result") or {}).get(result_key) or []
            url = items[0].get("url") if items and isinstance(items[0], dict) else None
            if not url:
                raise InvokeError(f"Kling AI completed without an output URL for {result_key}.")
            media_resp = requests.get(url, timeout=180)
            media_resp.raise_for_status()
            return media_resp.content, url
        time.sleep(poll_interval)

    raise InvokeError("Kling AI generation timed out while waiting for completion.")


# ── Kling MCP Streamable HTTP Transport (OAuth 2.1 + PKCE) ────────────


class _McpUnauthorizedError(Exception):
    """Raised when the Kling MCP gateway rejects the OAuth Bearer token (401/403)."""


def _snake_to_camel(name: str) -> str:
    parts = name.split("_")
    return parts[0] + "".join(p.capitalize() for p in parts[1:] if p)


def _camel_to_snake(name: str) -> str:
    out: list[str] = []
    for ch in name:
        if ch.isupper() and out:
            out.append("_")
        out.append(ch.lower())
    return "".join(out)


def _parse_mcp_rpc_response(response: Any, req_id: int, access_token: str) -> dict[str, Any]:
    """Decode a Streamable HTTP MCP response whether returned as application/json or text/event-stream."""
    headers = getattr(response, "headers", None) or {}
    content_type = str(headers.get("Content-Type") or headers.get("content-type") or "").lower()
    raw_text = getattr(response, "text", "") or ""

    envelope: dict[str, Any] | None = None
    if "text/event-stream" in content_type or raw_text.lstrip().startswith("data:") or "\ndata:" in raw_text:
        for line in raw_text.splitlines():
            stripped = line.strip()
            if not stripped.startswith("data:"):
                continue
            data_str = stripped[5:].strip()
            if not data_str or data_str == "[DONE]":
                continue
            try:
                candidate = json.loads(data_str)
            except ValueError:
                continue
            if isinstance(candidate, dict):
                if candidate.get("id") == req_id or "result" in candidate or "error" in candidate:
                    envelope = candidate
                    if candidate.get("id") == req_id:
                        break
    else:
        try:
            parsed = response.json()
        except ValueError:
            parsed = None
        if isinstance(parsed, dict):
            envelope = parsed
        elif isinstance(parsed, list):
            for item in parsed:
                if isinstance(item, dict) and item.get("id") == req_id:
                    envelope = item
                    break

    if not isinstance(envelope, dict):
        raise InvokeError("Kling MCP returned an unreadable JSON-RPC response.")
    if envelope.get("error"):
        err = envelope["error"]
        detail = err.get("message") if isinstance(err, dict) else str(err)
        raise InvokeError(_redact_secret(f"Kling MCP protocol error: {detail}", access_token)[:400])
    result = envelope.get("result")
    return result if isinstance(result, dict) else {}


def _unwrap_mcp_tool_body(result: dict[str, Any]) -> Any:
    if result.get("structuredContent") is not None:
        return result["structuredContent"]
    content = result.get("content")
    if isinstance(content, list) and len(content) == 1 and isinstance(content[0], dict):
        if content[0].get("type") == "text" and isinstance(content[0].get("text"), str):
            text = content[0]["text"]
            try:
                return json.loads(text)
            except ValueError:
                return text
    return content


def _extract_mcp_error(body: Any, access_token: str) -> str:
    if isinstance(body, dict):
        msg = body.get("message") or body.get("error") or body.get("detail") or json.dumps(body)
    else:
        msg = str(body or "Kling MCP tool returned an error.")
    return _redact_secret(str(msg), access_token)[:400]


class _KlingMcpClient:
    """Lightweight MCP Streamable HTTP client (initialize -> who_am_i / file_upload / tools/call)."""

    def __init__(self, mcp_url: str, access_token: str):
        self.mcp_url = mcp_url
        self.access_token = access_token
        self.session_id: str | None = None
        self._next_id = 0
        self._initialized = False

    def _headers(self) -> dict[str, str]:
        headers = {
            "Authorization": f"Bearer {self.access_token}",
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "X-Kling-Cli-Name": "klingai-dify-plugin",
            "X-Kling-Cli-Version": "0.0.2",
        }
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        return headers

    def _post(self, method: str, params: dict[str, Any] | None = None, *, is_notification: bool = False, timeout: int = 60) -> Any:
        payload: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            payload["params"] = params
        req_id: int | None = None
        if not is_notification:
            self._next_id += 1
            req_id = self._next_id
            payload["id"] = req_id

        try:
            response = requests.post(self.mcp_url, headers=self._headers(), json=payload, timeout=timeout)
        except requests.RequestException as exc:
            raise InvokeError(f"Kling MCP network request failed: {type(exc).__name__}") from exc

        resp_headers = getattr(response, "headers", None) or {}
        sid = resp_headers.get("Mcp-Session-Id") or resp_headers.get("mcp-session-id")
        if sid:
            self.session_id = str(sid)

        if response.status_code in (401, 403):
            raise _McpUnauthorizedError(f"HTTP {response.status_code}")
        if not getattr(response, "ok", 200 <= response.status_code < 300):
            raise InvokeError(
                _redact_secret(f"Kling MCP HTTP {response.status_code}: {getattr(response, 'text', '')[:250]}", self.access_token)
            )
        if is_notification or req_id is None or response.status_code == 202:
            return None
        return _parse_mcp_rpc_response(response, req_id, self.access_token)

    def ensure_initialized(self) -> None:
        if self._initialized:
            return
        self._post(
            "initialize",
            {
                "protocolVersion": _MCP_PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": _MCP_CLIENT_INFO,
            },
        )
        self._post("notifications/initialized", is_notification=True)
        self._initialized = True

    def call_tool(self, name: str, arguments: dict[str, Any], timeout: int = 60) -> Any:
        self.ensure_initialized()
        result = self._post("tools/call", {"name": name, "arguments": arguments}, timeout=timeout)
        body = _unwrap_mcp_tool_body(result or {})
        if isinstance(result, dict) and result.get("isError") is True:
            raise InvokeError(_extract_mcp_error(body, self.access_token))
        return body


def _infer_mime_and_filename(file_param: Any, fallback_name: str) -> tuple[str, str]:
    blob = getattr(file_param, "blob", b"") or b""
    filename = str(getattr(file_param, "filename", "") or fallback_name).strip() or fallback_name
    mime = str(getattr(file_param, "mime_type", "") or "").strip()
    if not mime:
        if blob.startswith(b"\x89PNG\r\n\x1a\n"):
            mime = "image/png"
        elif blob.startswith(b"\xff\xd8\xff"):
            mime = "image/jpeg"
        else:
            mime = "image/jpeg" if filename.lower().endswith((".jpg", ".jpeg")) else "image/png"
    return filename, mime


def _extract_uploaded_url(body: Any) -> str:
    if isinstance(body, dict):
        for key in ("url", "file_url", "fileUrl", "resource_url", "resourceUrl"):
            val = body.get(key)
            if isinstance(val, str) and val.startswith(("http://", "https://")):
                return val
        for val in body.values():
            found = _extract_uploaded_url(val)
            if found:
                return found
    elif isinstance(body, list):
        for item in body:
            found = _extract_uploaded_url(item)
            if found:
                return found
    return ""


def _upload_mcp_file(mcp: _KlingMcpClient, file_param: Any, fallback_name: str) -> str:
    if isinstance(file_param, str) and file_param.startswith(("http://", "https://")):
        return file_param
    blob = getattr(file_param, "blob", None)
    if not blob:
        url = getattr(file_param, "url", None)
        if isinstance(url, str) and url.startswith(("http://", "https://")):
            return url
        raise InvokeError("Uploaded image file has no readable binary content.")

    filename, mime = _infer_mime_and_filename(file_param, fallback_name)
    ticket_body = mcp.call_tool(
        "file_upload",
        {"filename": filename, "contentType": mime, "size": len(blob)},
    )
    if not isinstance(ticket_body, dict):
        raise InvokeError("Kling MCP file_upload returned an unexpected ticket payload.")
    ticket = str(ticket_body.get("ticket") or "").strip()
    upload_url = str(ticket_body.get("uploadUrl") or ticket_body.get("upload_url") or "").strip()
    if not ticket or not upload_url:
        raise InvokeError("Kling MCP file_upload response did not include ticket/uploadUrl.")

    try:
        upload_resp = requests.post(
            upload_url,
            data={"ticket": ticket},
            files={"file": (filename, blob, mime)},
            timeout=120,
        )
    except requests.RequestException as exc:
        raise InvokeError(f"Kling AI file upload transfer failed: {type(exc).__name__}") from exc
    if not getattr(upload_resp, "ok", 200 <= upload_resp.status_code < 300):
        raise InvokeError(f"Kling AI file upload failed with HTTP {upload_resp.status_code}.")
    try:
        uploaded_payload = upload_resp.json()
    except ValueError as exc:
        raise InvokeError("Kling AI file upload response was not valid JSON.") from exc
    url = _extract_uploaded_url(uploaded_payload)
    if not url:
        raise InvokeError("Kling AI file upload succeeded but returned no media URL.")
    return url


def _resolve_mcp_model_spec(who_am_i_body: Any, mcp_tool: str, requested_model: str | None) -> tuple[str, dict[str, Any]]:
    avail = {}
    if isinstance(who_am_i_body, dict):
        avail = who_am_i_body.get("availableModels") or who_am_i_body.get("available_models") or {}
    entry = avail.get(mcp_tool) if isinstance(avail, dict) else None
    models: list[dict[str, Any]] = []
    default_model = ""
    if isinstance(entry, dict):
        raw_models = entry.get("models")
        if isinstance(raw_models, list):
            models = [m for m in raw_models if isinstance(m, dict) and m.get("model")]
        default_model = str(entry.get("defaultModel") or entry.get("default_model") or "").strip()

    req = (requested_model or "").strip()
    if models:
        by_name = {str(m["model"]): m for m in models}
        if req and req in by_name:
            return req, by_name[req]
        if not req or req in _LEGACY_OPENAPI_MODELS:
            if default_model and default_model in by_name:
                return default_model, by_name[default_model]
            return str(models[0]["model"]), models[0]
        available_names = ", ".join(by_name.keys())
        raise InvokeError(f"Model '{req}' is not enabled for {mcp_tool} on this account. Available: {available_names}")

    if req and req not in _LEGACY_OPENAPI_MODELS:
        return req, {}
    fallback_defaults = {
        "text_to_video": "kling-video-v4_0",
        "image_to_video": "kling-video-v4_0",
        "text_to_image": "kling-image-v3_0",
        "image_to_image": "kling-image-v3_0",
    }
    return default_model or fallback_defaults[mcp_tool], {}


def _build_mcp_arguments(spec: dict[str, Any], params: dict[str, str | None]) -> list[dict[str, str]]:
    declared = spec.get("arguments") if isinstance(spec.get("arguments"), list) else []
    if declared:
        declared_names = [str(item.get("name") or "") for item in declared if isinstance(item, dict) and item.get("name")]
        normalized_lookup: dict[str, str] = {}
        for dname in declared_names:
            normalized_lookup[dname] = dname
            normalized_lookup[_camel_to_snake(dname)] = dname
            normalized_lookup[_snake_to_camel(dname)] = dname
        args: list[dict[str, str]] = []
        seen: set[str] = set()
        for key, value in params.items():
            if value is None or value == "":
                continue
            target = (
                normalized_lookup.get(key)
                or normalized_lookup.get(_camel_to_snake(key))
                or normalized_lookup.get(_snake_to_camel(key))
            )
            if target and target not in seen:
                args.append({"name": target, "value": str(value)})
                seen.add(target)
        return args

    return [{"name": key, "value": str(value)} for key, value in params.items() if value is not None and value != ""]


def _build_mcp_inputs(spec: dict[str, Any], mcp_tool: str, primary_url: str | None, tail_url: str | None) -> list[dict[str, str]]:
    if not primary_url and not tail_url:
        return []
    declared = spec.get("inputs") if isinstance(spec.get("inputs"), list) else []
    slot_names = [str(item.get("name") or "") for item in declared if isinstance(item, dict) and item.get("name")]
    tail_slots = [name for name in slot_names if any(tok in name.lower() for tok in ("tail", "last", "end"))]
    non_tail_slots = [name for name in slot_names if name not in tail_slots]

    default_primary = "first_image" if mcp_tool == "image_to_video" else "image_1"
    default_tail = "tail_image"
    inputs: list[dict[str, str]] = []
    if primary_url:
        primary_slot = non_tail_slots[0] if non_tail_slots else (slot_names[0] if slot_names else default_primary)
        inputs.append({"name": primary_slot, "inputType": "URL", "url": primary_url})
    if tail_url:
        tail_slot = tail_slots[0] if tail_slots else (non_tail_slots[1] if len(non_tail_slots) > 1 else default_tail)
        inputs.append({"name": tail_slot, "inputType": "URL", "url": tail_url})
    return inputs


def _extract_mcp_output_url(query_body: Any) -> str:
    if not isinstance(query_body, dict):
        return ""
    works = query_body.get("works")
    if isinstance(works, list):
        for work in works:
            if not isinstance(work, dict):
                continue
            for key in ("url", "urlWithoutWatermark", "resourceUrl", "videoUrl", "imageUrl"):
                val = work.get(key)
                if isinstance(val, str) and val.startswith(("http://", "https://")):
                    return val
    return _extract_uploaded_url(query_body)


def _acquire_mcp_token(credentials: dict[str, Any], tool: Any = None) -> tuple[str, UserSignIn | None]:
    mode = resolve_auth_mode(credentials)
    if mode == "oauth_token":
        token = str(credentials.get("oauth_access_token") or "").strip()
        if not token:
            raise InvokeError("Kling AI OAuth Bearer Token is required.")
        return token, None

    user_id = getattr(getattr(tool, "runtime", None), "user_id", None) if tool else None
    storage = getattr(getattr(tool, "session", None), "storage", None) if tool else None
    sign_in = UserSignIn(credentials, user_id, storage)
    return sign_in.access_token(), sign_in


def _execute_mcp_generation(
    credentials: dict[str, Any],
    mcp_tool: str,
    requested_model: str | None,
    params: dict[str, str | None],
    primary_file: Any = None,
    tail_file: Any = None,
    tool: Any = None,
    poll_interval: int = POLL_INTERVAL_SECONDS,
    max_attempts: int = MAX_POLL_ATTEMPTS,
) -> tuple[bytes, str]:
    region = get_region(credentials)
    access_token, sign_in = _acquire_mcp_token(credentials, tool=tool)

    def _connect_and_prepare(token: str) -> tuple[_KlingMcpClient, dict[str, Any]]:
        mcp = _KlingMcpClient(region.mcp_url, token)
        who_am_i_body = mcp.call_tool("who_am_i", {"tools": [mcp_tool]})
        model_name, spec = _resolve_mcp_model_spec(who_am_i_body, mcp_tool, requested_model)
        primary_url = _upload_mcp_file(mcp, primary_file, "image.png") if primary_file else None
        tail_url = _upload_mcp_file(mcp, tail_file, "tail_image.png") if tail_file else None
        envelope: dict[str, Any] = {
            "model": model_name,
            "arguments": _build_mcp_arguments(spec, params),
        }
        mcp_inputs = _build_mcp_inputs(spec, mcp_tool, primary_url, tail_url)
        if mcp_inputs:
            envelope["inputs"] = mcp_inputs
        return mcp, envelope

    try:
        mcp, envelope = _connect_and_prepare(access_token)
    except _McpUnauthorizedError as exc:
        if sign_in is None:
            raise InvokeError("Kling MCP rejected the OAuth Bearer token (401/403).") from exc
        access_token = sign_in.refresh_or_restart()
        try:
            mcp, envelope = _connect_and_prepare(access_token)
        except _McpUnauthorizedError as retry_exc:
            raise SignInRequired(sign_in.refresh_or_restart()) from retry_exc

    try:
        created = mcp.call_tool(mcp_tool, envelope)
    except _McpUnauthorizedError as exc:
        if sign_in is None:
            raise InvokeError("Kling MCP rejected the OAuth Bearer token (401/403).") from exc
        access_token = sign_in.refresh_or_restart()
        mcp = _KlingMcpClient(region.mcp_url, access_token)
        created = mcp.call_tool(mcp_tool, envelope)

    generation_id = ""
    if isinstance(created, dict):
        generation_id = str(created.get("generationId") or created.get("generation_id") or "").strip()
    if not generation_id:
        raise InvokeError("Kling MCP generation response did not include a generationId.")

    for _ in range(max_attempts):
        state = mcp.call_tool("query_tasks", {"generationId": generation_id})
        status = str((state or {}).get("status") or "").lower() if isinstance(state, dict) else ""
        if status in _MCP_SUCCESS_STATUSES:
            url = _extract_mcp_output_url(state)
            if not url:
                raise InvokeError("Kling MCP generation completed without a media URL.")
            media_resp = requests.get(url, timeout=180)
            media_resp.raise_for_status()
            return media_resp.content, url
        if status and status not in _MCP_PENDING_STATUSES:
            detail = state.get("message") or state.get("error") or f"status={status}" if isinstance(state, dict) else status
            raise InvokeError(_redact_secret(f"Kling AI generation failed: {detail}", access_token)[:400])
        time.sleep(poll_interval)

    raise InvokeError("Kling AI generation timed out while waiting for completion.")


def submit_video_and_poll(
    credentials: dict[str, Any],
    *,
    prompt: str,
    model: str | None = None,
    image: Any = None,
    last_frame: Any = None,
    negative_prompt: str | None = None,
    mode: str | None = None,
    duration: str | None = None,
    aspect_ratio: str | None = None,
    tool: Any = None,
) -> tuple[bytes, str]:
    """Dispatch video generation to Kling OpenAPI (api_key) or Kling MCP (/mcp/plugin via OAuth)."""
    if resolve_auth_mode(credentials) == "api_key":
        body: dict[str, Any] = {
            "model_name": str(model or "kling-v2-6"),
            "mode": str(mode or "std"),
            "duration": str(duration or "5"),
        }
        if prompt:
            body["prompt"] = prompt
        if negative_prompt:
            body["negative_prompt"] = negative_prompt
        if image:
            endpoint = "videos/image2video"
            body["image"] = encode_file_base64(image)
            if last_frame:
                body["image_tail"] = encode_file_base64(last_frame)
        else:
            endpoint = "videos/text2video"
            if aspect_ratio:
                body["aspect_ratio"] = str(aspect_ratio)
        return submit_and_poll(credentials, endpoint, body, result_key="videos")

    mcp_tool = "image_to_video" if image else "text_to_video"
    params: dict[str, str | None] = {
        "prompt": prompt or None,
        "negative_prompt": negative_prompt or None,
        "mode": str(mode) if mode else None,
        "duration": str(duration) if duration else None,
        "aspect_ratio": None if image else (str(aspect_ratio) if aspect_ratio else None),
    }
    try:
        return _execute_mcp_generation(
            credentials,
            mcp_tool,
            model,
            params,
            primary_file=image,
            tail_file=last_frame if image else None,
            tool=tool,
        )
    except UserAuthError as exc:
        raise InvokeError(str(exc)) from exc


def submit_image_and_poll(
    credentials: dict[str, Any],
    *,
    prompt: str,
    model: str | None = None,
    image: Any = None,
    aspect_ratio: str | None = None,
    tool: Any = None,
) -> tuple[bytes, str]:
    """Dispatch image generation to Kling OpenAPI (api_key) or Kling MCP (/mcp/plugin via OAuth)."""
    if resolve_auth_mode(credentials) == "api_key":
        body: dict[str, Any] = {
            "model_name": str(model or "kling-v2-1"),
            "prompt": prompt,
            "n": 1,
        }
        if image:
            body["image"] = encode_file_base64(image)
        if aspect_ratio:
            body["aspect_ratio"] = str(aspect_ratio)
        return submit_and_poll(credentials, "images/generations", body, result_key="images")

    mcp_tool = "image_to_image" if image else "text_to_image"
    params: dict[str, str | None] = {
        "prompt": prompt,
        "aspect_ratio": str(aspect_ratio) if aspect_ratio else None,
    }
    try:
        return _execute_mcp_generation(
            credentials,
            mcp_tool,
            model,
            params,
            primary_file=image,
            tool=tool,
        )
    except UserAuthError as exc:
        raise InvokeError(str(exc)) from exc
