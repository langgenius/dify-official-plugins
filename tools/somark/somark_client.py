"""Requests to the SoMark API for the Dify plugin.

Kept in line with the SoMark CLI (somark-py, somark-js), the MCP server and the skills:

- Three tiers. "official": somark.cn / somark.ai, with an API key, https only. "oxr": the OXR Free API at
  OXR_BASE_URL, with no credential and client-side limits (10 MB, 20 pages, 8 suffixes); a file over the
  limits is refused before upload, never truncated. "private": a private deployment, with its own key
  or none.
- A request carries at most one credential, and no empty `api_key` field. The OXR Free API gets none.
  The credential is the API key (form field `api_key`) or, after the browser sign-in, the access token
  (`Authorization: Bearer`), never both.
- Every parse submission carries an Idempotency-Key, generated once and reused by its retries, so that
  sending it again never creates a second task or charges twice.
- HTTP 401/403 answers carry a stable reason in `data.reason`; it is turned into a step the user can take.
- Rate limits (1101, 1124), HTTP 429/5xx and transport failures are retryable; everything else is not.

Testing only: SOMARK_API_BASE_URL, set in the plugin process (e.g. in .env for remote debugging), sends the
official tier to another SoMark server, such as a test environment. Same variable as the CLI and the MCP server.

This module only depends on `requests`, so it can be tested without the Dify runtime.
"""

from __future__ import annotations

import datetime
import json
import os
import random
import re
import uuid
import zlib
from dataclasses import dataclass, field
from typing import Any, Mapping, Optional
from urllib.parse import urlsplit

import requests

# ---------------------------------------------------------------- tiers

OFFICIAL_BASE_URLS = {
    "cn": "https://somark.cn/api/v1",  # Mainland China
    "global": "https://somark.ai/api/v1",  # Outside mainland China, including Hong Kong, Macau and Taiwan (China)
}
OFFICIAL_HOSTS = frozenset({
    "somark.cn", "www.somark.cn", "somark.ai", "www.somark.ai", "somark.tech", "www.somark.tech",
})
CUSTOM_CHOICE = "custom"

OXR_BASE_URL = "https://free-oxr.somark.cn/api/v1"
OXR_HOST = "free-oxr.somark.cn"
OXR_MAX_BYTES = 10 * 1024 * 1024
OXR_MAX_PAGES = 20
OXR_SUFFIXES = (".pdf", ".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".webp")

TIER_OFFICIAL = "official"
TIER_OXR = "oxr"
TIER_PRIVATE = "private"

API_BASE_ENV = "SOMARK_API_BASE_URL"  # testing only, see the module docstring
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})

# ---------------------------------------------------------------- retries

RETRY_CODES = frozenset({1101, 1124})  # rate limit / concurrency slots full
RETRY_HTTP_STATUSES = frozenset({429, 500, 502, 503, 504})
RUNNING_STATUSES = frozenset({"waiting", "queuing", "processing", "converting"})

# Reasons the parse entry gives in `data.reason` when it refuses a credential.
REASON_HINTS = {
    "key_without_project": (
        "This API key is not bound to a project. Choose a project for it in the SoMark workbench, then retry. "
        "/ 这个 API Key 还没有绑定项目，请到 SoMark 工作台为它选择项目后重试"
    ),
    "project_unavailable": (
        "The project of this API key is no longer available (it may have been deleted). Use another API key. "
        "/ 这个 API Key 所属的项目已不可用（可能已删除），请换一个 API Key"
    ),
    "multiple_credentials": (
        "A request can carry only one credential. "
        "/ 一次请求只能使用一种凭证"
    ),
    "invalid_token": (
        "The credential was rejected. Check the API key in the plugin settings. "
        "/ 凭证被拒绝，请检查插件配置里的 API Key"
    ),
}

CODE_HINTS = {
    1101: "SoMark is busy (rate limit). Retry later or lower the workflow concurrency. / SoMark 当前繁忙（限流），请稍后重试或降低工作流并发",
    1124: "SoMark is busy (concurrency limit). Retry later or lower the workflow concurrency. / SoMark 当前繁忙（并发已满），请稍后重试或降低工作流并发",
    1102: "Parsing timed out on the server. / 服务端解析超时",
    1104: "Unsupported file type. / 不支持的文件类型",
    1105: "Invalid parameter. / 参数无效",
    1106: "Invalid parameter or unknown task. / 参数无效或任务不存在",
    1107: "Invalid or missing API key. Check the API key in the plugin settings. / API Key 无效或缺失，请检查插件配置",
    1108: "Insufficient page balance. Top up in the SoMark workbench. / 页数余额不足，请到 SoMark 工作台充值",
    1118: "File too large. / 文件过大",
    1123: "Insufficient page balance. Top up in the SoMark workbench. / 页数余额不足，请到 SoMark 工作台充值",
    1132: "File too large. / 文件过大",
    1133: "Invalid parameter. / 参数无效",
    1137: "Parsing failed. / 解析失败",
    1206: "Invalid parameter, for example a date that is not a real YYYY-MM-DD date. / 参数无效（例如日期不是有效的 YYYY-MM-DD）",
}
AUTH_CODES = frozenset({1107})

# The same refusals, for a request that carried the sign-in access token: the fix is to sign in again.
REAUTHORIZE = (
    "The SoMark authorization in Dify has expired or was revoked. Authorize SoMark again (OAuth) in the plugin "
    "settings, or select another credential. / Dify 中的 SoMark 授权已失效或被撤销，请在插件配置里重新授权（OAuth），或换一个凭据"
)
SESSION_HINTS = {
    "invalid_token": REAUTHORIZE,
    "session_revoked": REAUTHORIZE,
    "session_expired": (
        "The SoMark authorization has reached its 30-day limit. Authorize SoMark again (OAuth) in the plugin settings. "
        "/ SoMark 授权已到期（最长 30 天），请在插件配置里重新授权（OAuth）"
    ),
    "project_unavailable": (
        "The project of this SoMark authorization is no longer available. Authorize SoMark again and choose a project. "
        "/ 这个 SoMark 授权所属的项目已不可用，请重新授权并选择项目"
    ),
    "multiple_credentials": REASON_HINTS["multiple_credentials"],
}


def _auth_hint(reason: Optional[str], code: Optional[int], status: Optional[int], session: bool) -> Optional[str]:
    """What the user can do about a refusal. `session`: the request carried the sign-in access token."""
    if session:
        hint = SESSION_HINTS.get(reason or "")
        if hint is None and (status in (401, 403) or code in AUTH_CODES):
            hint = REAUTHORIZE
        return hint
    hint = REASON_HINTS.get(reason or "")
    if hint is None and status in (401, 403):
        hint = CODE_HINTS.get(code if code is not None else -1) or REASON_HINTS["invalid_token"]
    return hint


class ConfigError(ValueError):
    """The plugin credentials cannot work. The message is safe to show."""


class ParameterError(ValueError):
    """A tool parameter is invalid. The message is safe to show."""


class SoMarkError(RuntimeError):
    """A SoMark request failed. `retryable` says whether sending it again may help."""

    def __init__(
        self,
        message: str,
        *,
        code: Optional[int] = None,
        status: Optional[int] = None,
        reason: Optional[str] = None,
        retryable: bool = False,
    ):
        super().__init__(message)
        self.code = code
        self.status = status
        self.reason = reason
        self.retryable = retryable

    @property
    def is_auth_error(self) -> bool:
        return self.status in (401, 403) or self.code in AUTH_CODES

    @property
    def is_rate_limit(self) -> bool:
        return self.code in RETRY_CODES or self.status == 429


@dataclass(frozen=True)
class Endpoint:
    """Where requests go, and the one credential they carry: an API key, a sign-in access token (bearer),
    or none. Credentials are left out of the repr, so that logging an Endpoint never shows them."""

    tier: str
    base_url: str
    api_key: Optional[str] = field(default=None, repr=False)
    bearer: Optional[str] = field(default=None, repr=False)

    @property
    def host(self) -> str:
        return urlsplit(self.base_url).netloc


def resolve_endpoint(credentials: Mapping[str, Any]) -> Endpoint:
    """Turn the plugin credentials into an Endpoint. Raises ConfigError when they cannot work.

    The address alone decides the tier, whichever option it came from: a custom address that is in
    fact official is official (https and a key required), and the OXR Free API's address is the OXR Free API.
    """
    choice = str(credentials.get("base_url") or "").strip()
    url = str(credentials.get("custom_base_url") or "").strip() if choice == CUSTOM_CHOICE else choice
    url = url.rstrip("/")
    api_key = str(credentials.get("api_key") or "").strip() or None

    if not url:
        raise ConfigError("Base URL is required")
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise ConfigError(f"Base URL is not a valid URL: {url}") from None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ConfigError("Base URL must start with http:// or https://")
    if parts.username or parts.password:
        raise ConfigError("Base URL must not contain a user name or password")

    host = parts.hostname.lower()
    if host == OXR_HOST:
        # The OXR Free API takes no credential: a key given here is never sent.
        return Endpoint(TIER_OXR, OXR_BASE_URL, None)
    if host in OFFICIAL_HOSTS:
        if parts.scheme != "https" or port not in (None, 443):
            raise ConfigError(
                f"SoMark official addresses must use https:// on the default port: {url} "
                "/ SoMark 官方地址必须使用 https://"
            )
        return Endpoint(TIER_OFFICIAL, official_api_override() or url, api_key)
    return Endpoint(TIER_PRIVATE, url, api_key)


def official_api_override() -> Optional[str]:
    """SOMARK_API_BASE_URL, when the plugin process has it: the official tier goes there instead (testing only).
    https, or http on a loopback host, as the CLI allows."""
    raw = os.environ.get(API_BASE_ENV, "").strip().rstrip("/")
    if not raw:
        return None
    try:
        parts = urlsplit(raw)
        parts.port  # noqa: B018 - raises ValueError for a bad port
    except ValueError:
        raise ConfigError(f"{API_BASE_ENV} is not a valid URL: {raw}") from None
    host = (parts.hostname or "").lower()
    if not host or parts.username or parts.password:
        raise ConfigError(f"{API_BASE_ENV} must be an address such as https://host/api/v1: {raw}")
    if parts.scheme == "https" or (parts.scheme == "http" and host in LOOPBACK_HOSTS):
        return raw
    raise ConfigError(f"{API_BASE_ENV} must use https:// (http:// only on 127.0.0.1 or localhost): {raw}")


def require_credential(endpoint: Endpoint) -> None:
    """The official API needs an API key or the browser sign-in; the OXR Free API and a private deployment may go without."""
    if endpoint.tier == TIER_OFFICIAL and not (endpoint.api_key or endpoint.bearer):
        raise ConfigError(
            "API Key is required when using the SoMark API. Add it in the plugin settings, authorize with the SoMark "
            "Authorize button, or choose the OXR Free API. / 使用 SoMark API 需要填写 API Key 或使用“授权”按钮登录，或改用 OXR Free API"
        )


def new_idempotency_key() -> str:
    """32 characters of [0-9a-f]: within the 16-64 [A-Za-z0-9_-] the API accepts."""
    return uuid.uuid4().hex


# ---------------------------------------------------------------- OXR Free API limits

def pdf_page_count(data: bytes) -> Optional[int]:
    """Pages of a PDF, read without a PDF library. None when it cannot be told.

    The root of the page tree, an object of /Type /Pages, holds the total in /Count. It is a plain object,
    or one of the objects compressed into an object stream (/Type /ObjStm).
    Same algorithm as somark_auth.py (skills) and tiers.ts (MCP).
    """

    def counts(chunk: bytes) -> list[int]:
        if not re.search(rb"/Type\s*/Pages\b", chunk):
            return []
        found = re.search(rb"/Count\s+(\d+)", chunk)
        return [int(found.group(1))] if found else []

    totals: list[int] = []
    for body in re.findall(rb"\d+\s+\d+\s+obj\b(.*?)\bendobj", data, re.S):
        head, marker, stream = body.partition(b"stream")
        if not marker or not re.search(rb"/Type\s*/ObjStm\b", head):
            totals += counts(body)
            continue
        first = re.search(rb"/First\s+(\d+)", head)
        try:
            plain = zlib.decompressobj().decompress(stream.lstrip(b"\r\n"))
        except zlib.error:
            continue
        if not first:
            continue
        start = int(first.group(1))
        try:
            offsets = [int(number) for number in plain[:start].split()[1::2]]
        except ValueError:
            continue
        for index, offset in enumerate(offsets):
            end = offsets[index + 1] if index + 1 < len(offsets) else len(plain) - start
            totals += counts(plain[start + offset:start + end])
    return max(totals) if totals else None


def _suffix(filename: str, extension: Optional[str] = None) -> str:
    name = (filename or "").strip().lower()
    dot = name.rfind(".")
    if dot > 0 and dot < len(name) - 1:
        return name[dot:]
    ext = (extension or "").strip().lower()
    if ext:
        return ext if ext.startswith(".") else f".{ext}"
    return ""


def check_oxr_upload(filename: str, data: bytes, extension: Optional[str] = None) -> None:
    """Refuse a file over the OXR Free API's limits before uploading it: that API would not parse all of it."""
    other = (
        "To parse it, choose the SoMark API (with an API key) in the plugin settings. "
        "/ 如需解析，请在插件配置中改用 SoMark API（需要 API Key）"
    )
    suffix = _suffix(filename, extension)
    if suffix not in OXR_SUFFIXES:
        raise SoMarkError(
            f"The OXR Free API does not take {suffix or 'files without an extension'}; only PDF, PNG, JPG, JPEG, "
            f"BMP, TIF, TIFF and WebP. The file was not uploaded. "
            f"/ OXR Free API 不支持 {suffix or '没有扩展名的'} 文件，仅支持 PDF、PNG、JPG、JPEG、BMP、TIF、TIFF、WebP，文件未上传。{other}"
        )
    size = len(data)
    if size > OXR_MAX_BYTES:
        mb = size / 1048576
        raise SoMarkError(
            f"The OXR Free API takes files up to 10 MB; this one is {mb:.2f} MB and was not uploaded. "
            f"/ OXR Free API 单个文件不超过 10 MB，当前文件为 {mb:.2f} MB，未上传。{other}"
        )
    if suffix != ".pdf":
        return
    pages = pdf_page_count(data)
    if pages is None:
        raise SoMarkError(
            "The OXR Free API takes up to 20 pages per file, and the page count of this PDF could not be read. "
            "It was not uploaded. / OXR Free API 单个文件不超过 20 页，无法确认当前 PDF 的页数，未上传。" + other
        )
    if pages > OXR_MAX_PAGES:
        raise SoMarkError(
            f"The OXR Free API takes up to 20 pages per file; this PDF has {pages}. It was not uploaded. "
            f"/ OXR Free API 单个文件不超过 20 页，当前 PDF 共 {pages} 页，未上传。{other}"
        )


# ---------------------------------------------------------------- requests

def _json_or_none(response: requests.Response) -> Optional[dict]:
    try:
        payload = response.json()
    except ValueError:
        return None
    return payload if isinstance(payload, dict) else None


def _int_or_none(value: Any) -> Optional[int]:
    if isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def reason_of(payload: Any) -> Optional[str]:
    """The stable reason the API gives, in `data.reason` (documented) or at the top level."""
    if not isinstance(payload, dict):
        return None
    data = payload.get("data")
    reason = data.get("reason") if isinstance(data, dict) else None
    reason = reason or payload.get("reason")
    return str(reason) if reason else None


def message_of(payload: Any) -> str:
    """The most descriptive error text of a response, or ''."""
    if not isinstance(payload, dict):
        return ""
    for key in ("message", "msg", "error", "detail"):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    data = payload.get("data")
    if isinstance(data, dict):
        for key in ("error_message", "error", "message", "msg", "detail"):
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return ""


def task_error_of(data: Any) -> str:
    """Why a task failed, from its `data` block."""
    if not isinstance(data, dict):
        return ""
    for key in ("error_message", "error", "message", "msg", "detail"):
        value = data.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _api_error(payload: dict, status: int, session: bool = False) -> SoMarkError:
    """An answer with HTTP 200 and a non-zero code."""
    code = _int_or_none(payload.get("code"))
    reason = reason_of(payload)
    server = message_of(payload)
    hint = _auth_hint(reason, code, None, session) or CODE_HINTS.get(code if code is not None else -1)
    text = f"SoMark API error (code={code})"
    if server:
        text += f": {server}"
    if hint and hint != server:
        text += f" — {hint}"
    return SoMarkError(
        text,
        code=code,
        status=status,
        reason=reason,
        retryable=code in RETRY_CODES,
    )


def _http_error(response: requests.Response, payload: Optional[dict], path: str, session: bool = False) -> SoMarkError:
    """An answer with HTTP 4xx/5xx, or a body that is not JSON."""
    status = response.status_code
    retryable = status in RETRY_HTTP_STATUSES
    if payload is None:
        return SoMarkError(
            f"SoMark service returned a non-JSON response (HTTP {status}) for {path}",
            status=status,
            retryable=retryable,
        )
    reason = reason_of(payload)
    code = _int_or_none(payload.get("code"))
    hint = _auth_hint(reason, code, status, session)
    server = message_of(payload) or response.reason or ""
    text = f"SoMark request failed (HTTP {status}"
    text += f", code={code})" if code is not None and code != status else ")"
    if server:
        text += f": {server}"
    if hint and hint != server:
        text += f" — {hint}"
    return SoMarkError(text, code=code, status=status, reason=reason, retryable=retryable or code in RETRY_CODES)


def _connection_error(endpoint: Endpoint, path: str, exc: Exception) -> SoMarkError:
    protocol = "HTTPS" if endpoint.base_url.startswith("https://") else "HTTP"
    kind = "timed out" if isinstance(exc, requests.Timeout) else "failed"
    return SoMarkError(
        f"Connection to the SoMark service at {endpoint.host}{path} over {protocol} {kind} ({type(exc).__name__}). "
        "Please make sure the service is running and reachable from the plugin runtime",
        retryable=True,
    )


def post_once(
    endpoint: Endpoint,
    path: str,
    data: Optional[Mapping[str, Any]] = None,
    files: Optional[Mapping[str, Any]] = None,
    *,
    idempotency_key: Optional[str] = None,
    timeout: float = 60,
) -> dict:
    """POST one request and return the JSON body of a successful answer (code 0).

    Raises SoMarkError; its `retryable` flag tells whether the caller may send the same request again.
    One credential at most: the sign-in access token as `Authorization: Bearer`, or else the API key in the
    `api_key` form field, only when there is one and the tier takes one. The OXR Free API gets neither.
    """
    form: dict[str, Any] = {key: value for key, value in (data or {}).items() if value is not None}
    form.pop("api_key", None)
    headers = {"Accept": "application/json"}
    session = bool(endpoint.bearer) and endpoint.tier != TIER_OXR
    if session:
        headers["Authorization"] = f"Bearer {endpoint.bearer}"
    elif endpoint.api_key and endpoint.tier != TIER_OXR:
        form["api_key"] = endpoint.api_key
    if idempotency_key:
        headers["Idempotency-Key"] = idempotency_key
    if not form and not files:
        # Nothing left to send (a usage query with the access token and no filter): requests would send no
        # Content-Type, and a form endpoint may refuse a body it cannot identify. Say it is an empty form.
        headers["Content-Type"] = "application/x-www-form-urlencoded"

    try:
        response = requests.post(
            endpoint.base_url + path,
            data=form,
            files=files,
            headers=headers,
            timeout=timeout,
        )
    except (requests.ConnectionError, requests.Timeout) as exc:
        raise _connection_error(endpoint, path, exc) from exc
    except (requests.exceptions.ChunkedEncodingError, requests.exceptions.ContentDecodingError) as exc:
        # The connection broke while the answer was being read: a transport failure, like a reset.
        # Sending again is safe: a parse submission carries its Idempotency-Key.
        raise _connection_error(endpoint, path, exc) from exc
    except requests.RequestException as exc:
        raise SoMarkError(f"Request to the SoMark service failed: {type(exc).__name__}: {exc}") from exc

    payload = _json_or_none(response)
    if response.status_code >= 400 or payload is None:
        raise _http_error(response, payload, path, session)
    if _int_or_none(payload.get("code")) != 0:
        raise _api_error(payload, response.status_code, session)
    return payload


def backoff_seconds(attempt: int, base: float = 1.0, cap: float = 10.0, jitter: float = 0.5) -> float:
    """Exponential backoff with jitter, so that concurrent workflow runs do not retry in step."""
    return min(base * (2 ** attempt), cap) + random.random() * jitter


def task_status(data: Any) -> str:
    """The task status in lower case: the API has answered both SUCCESS and success."""
    if not isinstance(data, dict):
        return ""
    return str(data.get("status") or "").strip().lower()


def describe_payload(payload: Any) -> str:
    """Short text for logs: never contains a credential (the API does not echo one)."""
    try:
        return json.dumps(payload, ensure_ascii=False)[:500]
    except (TypeError, ValueError):
        return repr(payload)[:500]


# ---------------------------------------------------------------- usage

_DATE_TEXT = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def require_usage_credential(endpoint: Endpoint) -> None:
    """/usage needs a credential (API key or sign-in) on every tier. The OXR Free API has no usage query."""
    if endpoint.tier == TIER_OXR:
        raise ConfigError(
            "The OXR Free API has no usage query. Choose the SoMark API (with an API key) in the plugin settings. "
            "/ OXR Free API 不支持用量查询，请在插件配置中改用 SoMark API（需要 API Key）"
        )
    if not (endpoint.api_key or endpoint.bearer):
        raise ConfigError(
            "Usage queries need an API key. Add it in the plugin settings. / 查询用量需要 API Key，请在插件配置里填写"
        )


def usage_filters(
    project_id: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
) -> dict[str, str]:
    """The /usage form: only the filters given. They narrow the used pages, never the remaining pages.

    Raises ParameterError for a date that is not a real YYYY-MM-DD date, or a start after the end,
    before anything is sent (the API would answer code 1206).
    """
    filters: dict[str, str] = {}
    for key, value in (("project_id", project_id), ("start_date", start_date), ("end_date", end_date)):
        text = str(value or "").strip()
        if text:
            filters[key] = text
    for key in ("start_date", "end_date"):
        text = filters.get(key)
        if text is None:
            continue
        try:
            if not _DATE_TEXT.match(text):
                raise ValueError(text)
            datetime.date.fromisoformat(text)
        except ValueError:
            raise ParameterError(
                f"{key} must be a real date in YYYY-MM-DD: {text} / {key} 必须是有效的 YYYY-MM-DD 日期：{text}"
            ) from None
    start, end = filters.get("start_date"), filters.get("end_date")
    if start and end and start > end:
        raise ParameterError(
            f"start_date ({start}) cannot be after end_date ({end}) / 开始日期（{start}）不能晚于结束日期（{end}）"
        )
    return filters


def _count(value: Any) -> int:
    number = _int_or_none(value)
    return number if number is not None else 0


def _pages(block: Mapping[str, Any], name: str, legacy: str) -> int:
    """Pages under the documented name (consumed_*), else under the name an older server used (total_pages)."""
    value = block.get(name)
    return _count(block.get(legacy) if value is None else value)


def _usage_block(data: Mapping[str, Any]) -> Optional[dict]:
    """Pages used in the window, in total and per project; None when the API sends no usage block.

    The API sends usage.consumed_total_pages and projects[].consumed_pages; older servers sent total_pages.
    Both are read, as the SoMark CLI does, and given back as total_pages."""
    raw = data.get("usage")
    if not isinstance(raw, dict):
        return None
    window = raw.get("range") if isinstance(raw.get("range"), dict) else {}
    projects = []
    for item in raw.get("projects") or []:
        if not isinstance(item, dict):
            continue
        project_id = item.get("project_id")
        projects.append({
            "project_id": None if project_id is None else str(project_id),
            "project_name": "" if item.get("project_name") is None else str(item.get("project_name")),
            "total_pages": _pages(item, "consumed_pages", "total_pages"),
        })
    return {
        "range": {"start_date": window.get("start_date"), "end_date": window.get("end_date")},
        "total_pages": _pages(raw, "consumed_total_pages", "total_pages"),
        "projects": projects,
    }


def parse_usage(payload: Mapping[str, Any], endpoint: Endpoint) -> dict:
    """The /usage answer in the shape the SoMark CLI gives it (somark-py Usage.from_api).

    Remaining pages are for the whole account. The daily and monthly free limits are None when the API
    does not send them. Without a dashboard link from the API, an official address gets its workbench.
    """
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    dashboard = data.get("dashboard_url")
    if not (isinstance(dashboard, str) and dashboard.strip()):
        host = urlsplit(endpoint.base_url).hostname
        dashboard = f"https://{host}/workbench" if endpoint.tier == TIER_OFFICIAL and host else None
    return {
        "remaining_paid_pages": _count(data.get("remaining_paid_pages")),
        "remaining_free_pages_today": _count(data.get("remaining_free_pages_today")),
        "remaining_free_pages_this_month": _count(data.get("remaining_free_pages_this_month")),
        "daily_free_limit": _int_or_none(data.get("daily_free_limit")),
        "monthly_free_limit": _int_or_none(data.get("monthly_free_limit")),
        "dashboard_url": dashboard.strip() if isinstance(dashboard, str) else None,
        "usage": _usage_block(data),
    }
