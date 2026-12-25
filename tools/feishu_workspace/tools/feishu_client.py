"""
Shared Feishu / Lark plumbing: which credential mode is in use, and how requests are sent.

Three kinds of credentials:

- Each user signs in (``auth_mode: per_user``): App ID + App Secret + the sign-in callback
  URL; every Dify user gets their own user_access_token (see ``user_auth``).
- App identity (``auth_mode: app``): App ID + App Secret; the tools act as the app (bot) with a
  tenant_access_token, like the older Feishu plugins.
- OAuth: one Feishu sign-in made from the Dify console; that one account acts for everybody
  using the workspace credential.

Every ID that goes into a URL path is encoded here, so a value chosen by the model cannot
change the request path.
"""

from dataclasses import dataclass, field
from typing import Any, Generator, Mapping
from urllib.parse import quote

import requests

from tools.user_auth import PRODUCT, SignInRequired, UserAuthError, UserSignIn, region_hosts


class FeishuError(Exception):
    """A Feishu call that could not be made or did not succeed; the message is shown to the user."""


# Body codes meaning the token itself was rejected (invalid, expired or revoked).
_TOKEN_REJECTED = {99991661, 99991663, 99991668, 99991677}
_HINTS = {
    99991672: "The app lacks this API permission: enable it in the developer console and publish a new app version.",
    99991679: "The signed-in user has not granted this permission: add the scope to the app, then sign out and sign in again.",
    99991400: f"{PRODUCT} is rate-limiting requests; wait a moment and retry.",
}


def auth_mode(credentials: Mapping[str, Any]) -> str:
    """'oauth', 'app' or 'per_user'."""
    if credentials.get("access_token"):
        return "oauth"
    mode = credentials.get("auth_mode")
    if mode in ("app", "per_user"):
        return mode
    # The per-user fields filled in without choosing the mode.
    return "per_user" if credentials.get("redirect_uri") else "app"


def is_per_user(credentials: Mapping[str, Any]) -> bool:
    return auth_mode(credentials) == "per_user"


def api_base(credentials: Mapping[str, Any]) -> str:
    try:
        return region_hosts(credentials.get("region"))[1]
    except UserAuthError as e:
        raise FeishuError(str(e)) from e


@dataclass
class FeishuContext:
    access_token: str = field(repr=False)
    base_url: str
    # "user" (a person's token) or "app" (tenant_access_token): some APIs only accept one of them.
    identity: str = "user"
    # Set for per-user sign-in, so a token Feishu rejects can be replaced by a new sign-in.
    sign_in: UserSignIn | None = field(default=None, repr=False)

    @property
    def headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.access_token}", "Content-Type": "application/json; charset=utf-8"}


def tenant_access_token(credentials: Mapping[str, Any]) -> str:
    """Sign in as the app itself (internal app)."""
    app_id = (credentials.get("client_id") or "").strip()
    app_secret = (credentials.get("client_secret") or "").strip()
    if not app_id or not app_secret:
        raise FeishuError("App ID and App Secret are required.")
    try:
        response = requests.post(
            f"{api_base(credentials)}/open-apis/auth/v3/tenant_access_token/internal",
            json={"app_id": app_id, "app_secret": app_secret},
            timeout=30,
        )
        payload = response.json()
    except requests.exceptions.RequestException as e:
        raise FeishuError(f"Could not reach {PRODUCT}: {e}") from e
    except ValueError as e:
        raise FeishuError(f"{PRODUCT} returned an unreadable answer ({response.status_code}).") from e
    if payload.get("code") != 0 or not payload.get("tenant_access_token"):
        raise FeishuError(f"App sign-in failed (code {payload.get('code')}): {payload.get('msg')}. Check the App ID and App Secret.")
    return payload["tenant_access_token"]


def resolve_context(credentials: Mapping[str, Any], tool: Any = None) -> FeishuContext:
    """
    The token to use. ``tool`` is the calling Tool; per-user sign-in needs its user ID and plugin
    storage. When that user has not signed in yet, the FeishuError message is the sign-in link.
    """
    base = api_base(credentials)
    mode = auth_mode(credentials)
    if mode == "per_user":
        if tool is None:
            raise FeishuError("Per-user sign-in is not available here.")
        sign_in = user_sign_in(credentials, tool)
        try:
            token = sign_in.access_token()
        except (SignInRequired, UserAuthError) as e:
            raise FeishuError(str(e)) from e
        if sign_in.just_signed_in:
            # @with_outputs tells the user which account they signed in with.
            tool._signed_in_as = sign_in.just_signed_in
        return FeishuContext(token, base, "user", sign_in)
    if mode == "app":
        return FeishuContext(tenant_access_token(credentials), base, "app")
    return FeishuContext(credentials["access_token"], base, "user")


def user_sign_in(credentials: Mapping[str, Any], tool: Any) -> UserSignIn:
    try:
        return UserSignIn(credentials, tool.runtime.user_id, tool.session.storage)
    except UserAuthError as e:
        raise FeishuError(str(e)) from e


def connect(tool: Any) -> Generator[Any, None, FeishuContext | None]:
    """``ctx = yield from connect(self)``: the context, or None after yielding why not (e.g. the sign-in link)."""
    try:
        return resolve_context(tool.runtime.credentials, tool)
    except FeishuError as e:
        yield tool.create_text_message(str(e))
        return None


def segment(value: Any) -> str:
    """Quote an ID for use as one URL path segment."""
    return quote(str(value).strip(), safe="")


def feishu_request(
    ctx: FeishuContext,
    method: str,
    path: str,
    *,
    params: Mapping[str, Any] | None = None,
    json_body: Any = None,
    timeout: int = 30,
) -> dict[str, Any]:
    """Call ``/open-apis/...`` and return the ``data`` object; any failure raises FeishuError."""
    extra: dict[str, Any] = {"json": json_body} if json_body is not None else {}
    try:
        response = requests.request(
            method,
            f"{ctx.base_url}{path}",
            headers=ctx.headers,
            params={k: v for k, v in (params or {}).items() if v not in (None, "")},
            timeout=timeout,
            **extra,
        )
    except requests.exceptions.RequestException as e:
        raise FeishuError(f"Network error: {e}") from e
    try:
        payload = response.json()
    except ValueError:
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    code = payload.get("code")
    if (response.status_code == 401 or code in _TOKEN_REJECTED) and ctx.sign_in is not None:
        # The user's token was revoked or the user left the organization: hand them a new sign-in link.
        raise FeishuError(ctx.sign_in.expired())
    if response.status_code >= 300 or code not in (0, None):
        detail = payload.get("msg") or response.text[:300]
        hint = _HINTS.get(code, "")
        if not hint and response.status_code == 404:
            hint = "Not found, or this account cannot see it: check the ID."
        raise FeishuError(
            f"{PRODUCT} API error {response.status_code}"
            + (f" (code {code})" if code is not None else "")
            + (f": {detail}" if detail else "")
            + (f" {hint}" if hint else "")
        )
    return payload.get("data") or {}


def require(tool_parameters: Mapping[str, Any], *names: str) -> list[str]:
    values = []
    for name in names:
        value = str(tool_parameters.get(name) or "").strip()
        if not value:
            raise FeishuError(f"{name} is required.")
        values.append(value)
    return values


def page_size(tool_parameters: Mapping[str, Any], default: int = 20, maximum: int = 50) -> int:
    try:
        value = int(tool_parameters.get("page_size") or default)
    except (TypeError, ValueError):
        value = default
    return max(1, min(value, maximum))
