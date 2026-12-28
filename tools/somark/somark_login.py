"""Sign in to SoMark in the browser and choose a project, for the Dify plugin (the Authorize button).

Dify's Authorize button is an OAuth redirect: Dify opens a page, and the browser must come back to Dify's
callback. SoMark's sign-in is the device flow the CLI, MCP server, skills and the DSH plugin use (the client
asks for an approval page, the user approves, the client trades its device code for tokens). For a client of
type "plugin" the SoMark server also takes Dify's callback address and a state, and its approval page sends
the browser back there once the user approves or cancels:

    Dify  --Authorize-->  provider   POST /requests with redirect_uri and state; keeps the device code under
                                     the state; Dify opens the SoMark approval page it returns
          the user signs in on SoMark, chooses a project and approves (or cancels)
          SoMark page --> Dify callback ?state=...            (or ?error=access_denied&state=...)
    Dify  --callback-->   provider   POST /token with the device code of that state; hands the tokens to
                                     Dify, which stores them, encrypted, as the credential
    Dify  --refresh-->    provider   POST /refresh with the stored refresh token, before they expire

No client secret is registered with SoMark: the device flow needs none. The client id (SOMARK_DIFY_CLIENT_ID)
is registered with the SoMark authorization service as client type "plugin", which is what lets it send a
redirect_uri. The SoMark server accepts only an https callback (http only on localhost / 127.0.0.1) with
Dify's callback path, and Dify must give its full address: set CONSOLE_API_URL on a self-hosted Dify.

The device codes are kept in memory for STATE_MAX_AGE_SECONDS (the 5 minutes Dify gives the callback), in the
plugin process that served the Authorize call. A restart of the plugin during an approval only means the user
presses Authorize again.

Safety. The approval page must be on the SoMark site the sign-in started from. The callback is accepted only
with a state this process issued, once. An access token is sent only to an official SoMark address, or to the
host of the server that issued it.

A parse may take 570 s, and a tool cannot renew a token by itself (the new refresh token would never reach
Dify, and the next refresh would look like a reused token, which revokes the session). So the plugin reports
expires_at EARLY_REFRESH_SECONDS before the real expiry: Dify then refreshes, and every run starts with at
least 10 minutes of token.

Testing only: SOMARK_AUTH_ORIGIN in the plugin process (e.g. in .env for remote debugging) signs in on another
SoMark server, such as a test environment; set SOMARK_API_BASE_URL with it. SOMARK_CLIENT_ID and
SOMARK_DEVICE_LABEL replace the client id and the device name, as in the other connectors.
"""

from __future__ import annotations

import datetime
import os
import re
import secrets
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Optional
from urllib.parse import urlsplit

import requests

from somark_client import (
    OFFICIAL_HOSTS,
    TIER_OFFICIAL,
    ConfigError,
    Endpoint,
    message_of,
    reason_of,
    resolve_endpoint,
)

SOMARK_DIFY_CLIENT_ID = "somark-dify"
CLIENT_ID_ENV = "SOMARK_CLIENT_ID"
DEVICE_LABEL_ENV = "SOMARK_DEVICE_LABEL"
AUTH_ORIGIN_ENV = "SOMARK_AUTH_ORIGIN"  # testing only, see the module docstring
DEFAULT_DEVICE_LABEL = "Dify"
DEVICE_LABEL_MAX = 64

# Site codes, as in the CLI: cn is mainland China, global is everywhere else.
AUTH_ORIGINS = {"cn": "https://somark.cn", "global": "https://somark.ai"}
DEFAULT_SITE = "cn"
REQUESTS_PATH = "/api/v2/integration_auth/requests"
TOKEN_PATH = "/api/v2/integration_auth/token"
REFRESH_PATH = "/api/v2/integration_auth/refresh"

EARLY_REFRESH_SECONDS = 600  # report expires_at this much before the real expiry (see the docstring)
DEFAULT_EXPIRES_IN = 600  # seconds the user has on the approval page
DEFAULT_TOKEN_TTL = 900
SESSION_LIFETIME_SECONDS = 30 * 24 * 3600
STATE_MAX_AGE_SECONDS = 300  # what Dify gives the callback
MAX_PENDING = 200  # pending approvals kept at once
TOKEN_ATTEMPTS = 3  # the callback asks /token this many times while the server is busy
REQUEST_TIMEOUT = 30
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
CALLBACK_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost"})  # where SoMark returns over plain http
OAUTH_CREDENTIAL_TYPE = "oauth2"  # dify_plugin CredentialType.OAUTH

# Dify's OAuth callback path: {CONSOLE_API_URL}/console/api/oauth/plugin/<org>/<plugin>/<provider>/tool/callback.
# CONSOLE_API_URL may carry a path (Dify under a sub-path). The SoMark server checks the same shape.
_SEGMENT = r"/(?!\.+(?:/|$))[A-Za-z0-9._~-]+"
CALLBACK_PATH = re.compile(r"(?:%s)*/console/api/oauth/plugin(?:%s){3}/tool/callback" % (_SEGMENT, _SEGMENT))

AUTHORIZE_AGAIN = "Authorize SoMark again (OAuth) in the plugin settings. / 请在插件配置里重新授权 SoMark（OAuth）"
REFRESH_REFUSALS = {
    "refresh_token_reused": (
        "The SoMark authorization was revoked by the server (refresh token reuse). " + AUTHORIZE_AGAIN
    ),
    "session_revoked": (
        "The SoMark authorization was revoked (in the SoMark workbench, or by a password change). " + AUTHORIZE_AGAIN
    ),
    "session_expired": "The SoMark authorization has reached its 30-day limit. " + AUTHORIZE_AGAIN,
    "project_unavailable": (
        "The authorized SoMark project is no longer available. Authorize again and choose a project. "
        "/ 授权的 SoMark 项目已不可用，请重新授权并选择项目"
    ),
}


class LoginError(ValueError):
    """The sign-in could not be started, finished or renewed. The message is safe to show.

    `reason`: the service's reason, or one of refused, unreachable, denied, expired, unsupported, config.
    `transient`: the service could not be reached or was busy; trying later may work.
    """

    def __init__(self, message: str, *, reason: Optional[str] = None, transient: bool = False):
        super().__init__(message)
        self.reason = reason
        self.transient = transient


# ---------------------------------------------------------------- addresses

def checked_origin(origin: str) -> str:
    """An authorization server given by hand: https, or http on a loopback host for local testing (as the CLI)."""
    text = str(origin or "").strip().rstrip("/")
    try:
        parts = urlsplit(text)
        parts.port  # noqa: B018 - raises ValueError for a bad port
    except ValueError:
        raise ConfigError(f"The authorization server is not a valid address: {text}") from None
    host = (parts.hostname or "").lower()
    if not host or parts.username or parts.password or parts.path or parts.query or parts.fragment:
        raise ConfigError(
            f"The authorization server must be an origin such as https://somark.cn, without a path: {text} "
            "/ 授权服务地址只填协议和域名，例如 https://somark.cn"
        )
    if parts.scheme == "https" or (parts.scheme == "http" and host in LOOPBACK_HOSTS):
        return f"{parts.scheme}://{parts.netloc}"
    raise ConfigError(
        f"The authorization server must use https:// (http:// only on 127.0.0.1 or localhost, for testing): {text} "
        "/ 授权服务地址必须使用 https://（仅本机测试可用 http://127.0.0.1）"
    )


def site_of(value: Any) -> str:
    site = str(value or DEFAULT_SITE).strip().lower()
    if site == "ai":  # what earlier builds saved for the global site
        site = "global"
    if site not in AUTH_ORIGINS:
        raise ConfigError(f"Unknown SoMark site in the OAuth client settings: {site} / OAuth 客户端设置里的 SoMark 站点无效")
    return site


def origin_of(site: Any) -> str:
    """The SoMark site that signs users in: SOMARK_AUTH_ORIGIN (testing only), else the chosen site."""
    override = os.environ.get(AUTH_ORIGIN_ENV, "").strip()
    return checked_origin(override) if override else AUTH_ORIGINS[site_of(site)]


def check_redirect_uri(value: Any) -> str:
    """Dify's own OAuth callback, as a full address the SoMark page can send the browser back to."""
    text = str(value or "").strip()
    try:
        parts = urlsplit(text)
        parts.port  # noqa: B018 - raises ValueError for a bad port
    except ValueError:
        parts = urlsplit("")
    if not parts.path or CALLBACK_PATH.fullmatch(parts.path) is None or parts.query or parts.fragment:
        raise LoginError(
            "The sign-in was not started from Dify's Authorize button. / 登录不是从 Dify 的“授权”按钮发起的",
            reason="refused",
        )
    host = (parts.hostname or "").lower()
    if not parts.scheme and not host:
        raise LoginError(
            "Dify gave its OAuth callback without its address, so SoMark cannot send the browser back. "
            "Set CONSOLE_API_URL in Dify's .env (for example http://localhost) and restart Dify. "
            "/ Dify 的回调地址没有域名，SoMark 无法跳回。请在 Dify 的 .env 里设置 CONSOLE_API_URL"
            "（例如 http://localhost）后重启 Dify",
            reason="config",
        )
    if parts.username or parts.password or not host:
        raise LoginError(
            "The sign-in was not started from Dify's Authorize button. / 登录不是从 Dify 的“授权”按钮发起的",
            reason="refused",
        )
    if not (parts.scheme == "https" or (parts.scheme == "http" and host in CALLBACK_LOOPBACK_HOSTS)):
        raise LoginError(
            f"SoMark returns only to Dify over https (http only on localhost), and this Dify is at {parts.scheme}://"
            f"{parts.netloc}. Open Dify over https, or use an API Key credential. "
            f"/ SoMark 只能跳回 https 的 Dify 地址（本机测试可用 http://localhost），当前 Dify 地址是 "
            f"{parts.scheme}://{parts.netloc}。请用 https 访问 Dify，或改用 API Key 配置",
            reason="config",
        )
    return text


def same_api(left: Any, right: Any) -> bool:
    return str(left or "").rstrip("/") == str(right or "").rstrip("/")


def api_base_allowed(base_url: str, origin: str) -> bool:
    """An access token may be sent to an official SoMark https address, to the https host of the server that
    issued it (a test environment), or to a loopback address when that server is on loopback (local testing)."""
    try:
        parts = urlsplit(base_url)
        parts.port  # noqa: B018
    except ValueError:
        return False
    host = (parts.hostname or "").lower()
    if not host or parts.username or parts.password:
        return False
    origin_host = (urlsplit(origin).hostname or "").lower()
    if parts.scheme == "https" and (host in OFFICIAL_HOSTS or host == origin_host):
        return True
    return parts.scheme in ("http", "https") and host in LOOPBACK_HOSTS and origin_host in LOOPBACK_HOSTS


def trusted_page(uri: str, origin: str) -> bool:
    """The approval page must be on the site the sign-in started from."""
    try:
        target, source = urlsplit(uri), urlsplit(origin)
        target.port  # noqa: B018
    except ValueError:
        return False
    host = (target.hostname or "").lower()
    if not host or host != (source.hostname or "").lower() or target.username or target.password:
        return False
    if target.scheme == "https":
        return True
    return target.scheme == "http" and source.scheme == "http" and host in LOOPBACK_HOSTS


# ---------------------------------------------------------------- the service

Post = Callable[[str, Mapping[str, Any]], "tuple[int, dict, int]"]


def post_json(url: str, body: Mapping[str, Any]) -> "tuple[int, dict, int]":
    """POST JSON. Returns (status, payload, retry_after); status 0 means the service could not be reached."""
    try:
        response = requests.post(
            url,
            json=dict(body),
            headers={"Accept": "application/json"},
            timeout=REQUEST_TIMEOUT,
            allow_redirects=False,
        )
    except requests.RequestException:
        return 0, {}, 0
    try:
        payload = response.json()
    except ValueError:
        payload = {}
    try:
        retry_after = int(response.headers.get("Retry-After") or 0)
    except ValueError:
        retry_after = 0
    return response.status_code, payload if isinstance(payload, dict) else {}, max(retry_after, 0)


def _data(payload: Mapping[str, Any]) -> Optional[dict]:
    if payload.get("code") not in (0, None):
        return None
    data = payload.get("data")
    return data if isinstance(data, dict) else None


def _unexpected(detail: str = "") -> LoginError:
    suffix = f" ({detail})" if detail else ""
    return LoginError(
        f"The SoMark sign-in service returned an unexpected answer{suffix}. / SoMark 登录服务返回异常{suffix}"
    )


def _shape(data: Mapping[str, Any]) -> str:
    """Which fields came back, without their values: enough to find a contract mismatch."""
    return "fields: " + ", ".join(sorted(str(key) for key in data))


def _positive_int(value: Any, default: int) -> Optional[int]:
    if value in (None, "", 0):
        return default
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def client_id_of() -> str:
    return os.environ.get(CLIENT_ID_ENV, "").strip() or SOMARK_DIFY_CLIENT_ID


def device_label_of() -> str:
    text = os.environ.get(DEVICE_LABEL_ENV, "").strip()
    printable = "".join(ch for ch in text if ch.isprintable()).strip()[:DEVICE_LABEL_MAX].strip()
    return printable or DEFAULT_DEVICE_LABEL


# ---------------------------------------------------------------- the sign-ins waiting for Dify's callback

@dataclass
class Flow:
    """A sign-in waiting for the user's approval on the SoMark page, kept under its state."""

    origin: str
    client_id: str
    device_code: str
    expires_at: float


_lock = threading.RLock()
_flows: "dict[str, Flow]" = {}


def _forget_old(now: float) -> None:
    for key, flow in list(_flows.items()):
        if flow.expires_at <= now:
            del _flows[key]


def _remember(table: dict, key: str, value: Any) -> None:
    table[key] = value
    while len(table) > MAX_PENDING:  # the oldest first
        del table[next(iter(table))]


def reset_state() -> None:
    """For tests: forget everything pending."""
    with _lock:
        _flows.clear()


# ---------------------------------------------------------------- 1. Authorize (the provider)

def authorization_url(
    redirect_uri: str,
    system_credentials: Mapping[str, Any],
    post: Post = post_json,
    now: Optional[float] = None,
) -> str:
    """Ask the chosen SoMark site for an approval page that returns to Dify's callback; Dify opens it."""
    origin = origin_of(site_of(system_credentials.get("region")))
    redirect = check_redirect_uri(redirect_uri)
    moment = time.time() if now is None else now
    state = secrets.token_urlsafe(24)
    client_id = client_id_of()
    body = {
        "client_id": client_id,
        "authorization_mode": "project",
        "device_label": device_label_of(),
        "redirect_uri": redirect,
        "state": state,
    }
    status, payload, _ = post(origin + REQUESTS_PATH, body)
    if status == 0:
        raise LoginError(
            f"Could not reach the SoMark sign-in service at {origin}. Try again later. "
            f"/ 无法连接 SoMark 登录服务 {origin}，请稍后重试",
            reason="unreachable",
            transient=True,
        )
    created = _data(payload) if status == 200 else None
    if created is None:
        said = message_of(payload)
        if status != 200 or said:
            detail = ": ".join(part for part in (f"HTTP {status}" if status != 200 else "", said) if part)
            hint = (
                " If this SoMark site does not support browser sign-in for Dify yet, use an API Key credential. "
                "/ 如果该 SoMark 站点还不支持 Dify 网页授权，请改用 API Key 配置"
                if status == 400 else ""
            )
            raise LoginError(
                f"The SoMark sign-in service refused the request ({detail}). "
                f"/ SoMark 登录服务拒绝了请求（{detail}）{hint}",
                reason="refused",
            )
        raise _unexpected()
    uri = str(created.get("verification_uri") or "")
    device_code = str(created.get("device_code") or "")
    expires_in = _positive_int(created.get("expires_in"), DEFAULT_EXPIRES_IN)
    if not created.get("request_id") or not uri or not device_code or not expires_in:
        raise _unexpected()
    if not trusted_page(uri, origin):
        raise LoginError(
            "The SoMark sign-in page is not on the site this sign-in started from. "
            "/ 登录页面不在发起登录的 SoMark 站点上",
            reason="refused",
        )
    flow = Flow(origin, client_id, device_code, moment + min(expires_in, STATE_MAX_AGE_SECONDS))
    with _lock:
        _forget_old(moment)
        _remember(_flows, state, flow)
    return uri


def _session_expiry(value: Any, now: float) -> float:
    text = str(value or "").strip()
    if not text:
        return now + SESSION_LIFETIME_SECONDS
    if not re.search(r"(Z|[+-]\d{2}:?\d{2})$", text):
        text += "Z"
    try:
        return datetime.datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return now + SESSION_LIFETIME_SECONDS


def credentials_from(flow: Flow, data: Mapping[str, Any], now: float) -> "tuple[dict, int]":
    """The credentials Dify stores for an approved sign-in, and the expires_at to report (early: see the docstring)."""
    access, refresh = str(data.get("access_token") or ""), str(data.get("refresh_token") or "")
    base_url = str(data.get("base_url") or "").strip().rstrip("/")
    if data.get("api_key") and not access:
        raise LoginError(
            "Project authorization is not available on this SoMark site yet. Use an API Key credential instead. "
            "/ 当前 SoMark 站点尚未开通项目授权，请改用 API Key 配置",
            reason="unsupported",
        )
    loopback = (urlsplit(flow.origin).hostname or "").lower() in LOOPBACK_HOSTS
    approved = data.get("status") == "approved" if "status" in data else loopback
    session_id = _positive_int(data.get("session_id"), 0)
    expires_in = _positive_int(data.get("expires_in"), DEFAULT_TOKEN_TTL)
    if not approved or not access or not refresh or not base_url or not session_id or not expires_in:
        raise _unexpected(_shape(data))
    if not api_base_allowed(base_url, flow.origin):
        raise LoginError(
            f"The SoMark authorization names an API address that is not SoMark's: {base_url}. "
            "The token was not used. / SoMark 授权返回的 API 地址不是 SoMark 官方地址，令牌未被使用",
            reason="refused",
        )
    nested = data.get("project")
    project = nested if isinstance(nested, dict) else {"id": data.get("project_id"), "name": data.get("project_name")}
    project_id = project.get("id")
    credentials = {
        "access_token": access,
        "refresh_token": refresh,
        "base_url": base_url,
        "auth_origin": flow.origin,
        "client_id": flow.client_id,
        "session_id": str(session_id),
        "project_id": "" if project_id is None else str(project_id),
        "project_name": str(project.get("name") or ""),
        "account_label": str(data.get("account_label") or ""),
        "session_expires_at": str(int(_session_expiry(data.get("session_expires_at"), now))),
    }
    return credentials, max(int(now), int(now) + expires_in - EARLY_REFRESH_SECONDS)


# ---------------------------------------------------------------- 3. the callback and the refresh (the provider)

def claim_credentials(
    args: Mapping[str, Any],
    post: Post = post_json,
    now: Optional[float] = None,
    sleep: Callable[[float], None] = time.sleep,
) -> "tuple[dict, int]":
    """Dify's callback, where the SoMark page sent the browser: trade the device code kept under the state for
    the tokens. Returns (credentials, expires_at)."""
    error = str(args.get("error") or "")
    state = str(args.get("state") or "")
    moment = time.time() if now is None else now
    with _lock:
        _forget_old(moment)
        flow = _flows.pop(state, None) if state else None  # once: a second visit of the callback fails
    if error:
        if error == "access_denied":
            raise LoginError("The SoMark authorization was cancelled. / SoMark 授权已取消", reason=error)
        detail = str(args.get("error_description") or error)
        raise LoginError(f"SoMark authorization failed: {detail} / SoMark 授权失败：{detail}", reason=error)
    if flow is None:
        raise LoginError(
            "The SoMark authorization answer is not valid or has expired (more than 5 minutes, another browser, "
            "or the plugin restarted). Press Authorize again. "
            "/ SoMark 授权结果无效或已过期（超过 5 分钟、换了浏览器或插件重启过），请重新点击“授权”",
            reason="expired",
        )
    for attempt in range(TOKEN_ATTEMPTS):
        status, payload, retry_after = post(
            flow.origin + TOKEN_PATH, {"client_id": flow.client_id, "device_code": flow.device_code}
        )
        reason = reason_of(payload) or ""
        if status == 403 or reason == "access_denied":
            raise LoginError("The SoMark authorization was cancelled. / SoMark 授权已取消", reason="denied")
        if status == 410 or reason == "expired_token" or status in (404, 409):
            raise LoginError(
                "The SoMark approval expired or was already used. Press Authorize again. "
                "/ SoMark 授权已过期或已被使用，请重新点击“授权”",
                reason="expired",
            )
        data = _data(payload) if status == 200 else None
        waiting = status in (0, 429) or status >= 500 or (data is not None and data.get("status") == "pending")
        if waiting:
            # the page sends the browser back only after the approval is saved, so this is a busy server
            if attempt + 1 < TOKEN_ATTEMPTS:
                sleep(min(max(retry_after, 1), 3))
                continue
            raise LoginError(
                "The SoMark sign-in service is busy. Press Authorize again. "
                "/ SoMark 登录服务繁忙，请重新点击“授权”",
                reason="unreachable",
                transient=True,
            )
        if status != 200:
            raise _unexpected(f"HTTP {status}")
        if data is None:
            raise _unexpected()
        return credentials_from(flow, data, moment)
    raise _unexpected()  # not reached


def refresh_credentials(
    credentials: Mapping[str, Any],
    post: Post = post_json,
    now: Optional[float] = None,
) -> "tuple[dict, int]":
    """A new pair of tokens for the stored ones. The authorization server is the one that issued them."""
    refresh_token = str(credentials.get("refresh_token") or "")
    if not refresh_token:
        raise LoginError("The SoMark authorization has no refresh token. " + AUTHORIZE_AGAIN)
    stored_origin = str(credentials.get("auth_origin") or "").strip()
    origin = checked_origin(stored_origin) if stored_origin else origin_of(DEFAULT_SITE)
    client_id = str(credentials.get("client_id") or "").strip() or client_id_of()

    url = origin + REFRESH_PATH
    body = {"client_id": client_id, "refresh_token": refresh_token}
    status, payload, _ = post(url, body)
    if status == 409 and reason_of(payload) == "refresh_conflict":
        status, payload, _ = post(url, body)
    if status in (0, 429) or status >= 500:
        raise LoginError(
            "Could not renew the SoMark authorization: the authorization service is busy or unreachable. "
            "Try again later. / 暂时无法续期 SoMark 授权，请稍后重试",
            transient=True,
        )
    if status != 200:
        reason = reason_of(payload) or ""
        if reason == "client_disabled":
            raise LoginError(
                f"The SoMark application {client_id} is disabled for now. Try again later, or use an API Key "
                f"credential. / SoMark 应用 {client_id} 已被停用，请稍后再试，或改用 API Key 配置",
                reason=reason,
            )
        raise LoginError(
            REFRESH_REFUSALS.get(reason, "The SoMark authorization is no longer valid. " + AUTHORIZE_AGAIN),
            reason=reason or None,
        )
    data = _data(payload) or {}
    access, refresh = str(data.get("access_token") or ""), str(data.get("refresh_token") or "")
    expires_in = _positive_int(data.get("expires_in"), DEFAULT_TOKEN_TTL)
    if not access or not refresh or not expires_in:
        raise _unexpected(_shape(data))
    moment = time.time() if now is None else now
    renewed = dict(credentials)
    renewed.update({"access_token": access, "refresh_token": refresh, "auth_origin": origin})
    return renewed, max(int(moment), int(moment) + expires_in - EARLY_REFRESH_SECONDS)


# ---------------------------------------------------------------- 4. the tools

def is_oauth(credential_type: Any, credentials: Mapping[str, Any]) -> bool:
    """Dify says which kind of credential it passed; an access token among the credentials says it too."""
    value = getattr(credential_type, "value", credential_type)
    return str(value or "") == OAUTH_CREDENTIAL_TYPE or bool(credentials.get("access_token"))


def oauth_endpoint(credentials: Mapping[str, Any]) -> Endpoint:
    """The official API, with the access token of the sign-in. Sent only to the address the sign-in gave."""
    token = str(credentials.get("access_token") or "").strip()
    if not token:
        raise ConfigError("The SoMark authorization is incomplete. " + AUTHORIZE_AGAIN)
    origin = str(credentials.get("auth_origin") or AUTH_ORIGINS[DEFAULT_SITE])
    base = str(credentials.get("base_url") or "").strip().rstrip("/")
    if not api_base_allowed(base, origin):
        raise ConfigError(
            f"The SoMark authorization names an API address that is not SoMark's: {base or '(none)'}. "
            "The token was not used. / SoMark 授权返回的 API 地址不是 SoMark 官方地址，令牌未被使用"
        )
    return Endpoint(TIER_OFFICIAL, base, None, bearer=token)


def runtime_endpoint(runtime: Any) -> Endpoint:
    """Where a tool sends its requests, and with which credential, from the credential Dify selected: the
    sign-in (Authorize button) or the API Key form."""
    credentials = runtime.credentials or {}
    if is_oauth(getattr(runtime, "credential_type", None), credentials):
        return oauth_endpoint(credentials)
    return resolve_endpoint(credentials)
