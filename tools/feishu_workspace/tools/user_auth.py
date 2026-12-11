"""
"Each user signs in" mode: every chat user acts with their own Feishu / Lark account.

The workspace credential only holds the Feishu app (App ID, App Secret), the region and
the URL of this plugin's sign-in callback endpoint. A user's token is obtained the first
time a tool needs it:

1. the tool finds no token for ``runtime.user_id``, saves a pending sign-in (random
   state + PKCE verifier) and returns a short sign-in link as its result, so the agent
   can hand it to the user;
2. Feishu redirects the browser to the callback endpoint, which only stores the
   authorization code under its state (it holds no secret and cannot redeem it);
3. on the user's next request the tool redeems the code with the App Secret and the
   PKCE verifier and keeps the token in plugin storage.

Everything stored per user is encrypted with a key derived from the App Secret, so
plugin storage alone does not reveal a token, and rotating the secret signs everybody
out. Tokens never appear in tool output.

Feishu specifics (OAuth v2, ``/open-apis/authen/v2/oauth/token``):

- a refresh token is only issued when ``offline_access`` is requested (and enabled for
  the app), and it is single-use: every refresh returns a new one that must be stored;
- refresh tokens expire too (``refresh_token_expires_in``), after which the user has to
  sign in again.
"""

import base64
import hashlib
import json
import secrets
import time
import urllib.parse
from typing import Any, Mapping

import requests
from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

PLUGIN = "feishu"
PRODUCT = "Feishu"
CALLBACK_PATH = "/feishu/callback"

# User-identity scopes requested at sign-in. Every one must also be enabled for the app in the
# developer console (Permissions & Scopes > user token scopes), or Feishu rejects the sign-in.
# The credential's "Scopes" field overrides this list; offline_access is always added.
SCOPE = (
    "offline_access "
    "docx:document docs:document.content:read drive:drive search:docs:read wiki:wiki "
    "im:message im:message.send_as_user im:chat:readonly "
    "search:message im:message.p2p_msg:get_as_user im:message.group_msg:get_as_user contact:user.basic_profile:readonly "
    "calendar:calendar task:task:read task:task:write "
    "bitable:app sheets:spreadsheet"
)

REGIONS = {
    # region: (accounts host for the sign-in page, open platform API host)
    "feishu": ("https://accounts.feishu.cn", "https://open.feishu.cn"),
    "lark": ("https://accounts.larksuite.com", "https://open.larksuite.com"),
}


def region_hosts(region: str | None) -> tuple[str, str]:
    try:
        return REGIONS[(region or "feishu").strip().lower()]
    except KeyError:
        raise UserAuthError(f"Unknown region '{region}'. Use 'feishu' (China) or 'lark' (international).")


def authorize_url(region: str | None) -> str:
    return f"{region_hosts(region)[0]}/open-apis/authen/v1/authorize"


def token_url(region: str | None) -> str:
    return f"{region_hosts(region)[1]}/open-apis/authen/v2/oauth/token"


def userinfo_url(region: str | None) -> str:
    return f"{region_hosts(region)[1]}/open-apis/authen/v1/user_info"


_EXPIRED_INTRO = (
    "The user signed in, but came back to the chat after the sign-in had expired (it has to be finished "
    "within about 5 minutes). Give them this exact link to sign in again (valid for 15 minutes), ask them "
    "to reply as soon as they have signed in, and call this tool again after they say they are done:\n"
)
# A sign-in link stays usable this long; Feishu authorization codes live about 5 minutes.
_PENDING_TTL = 15 * 60
# Refresh an access token this many seconds before it expires.
_EXPIRY_MARGIN = 120
# Token endpoint errors meaning "this code / refresh token is no longer usable: sign in again".
_START_OVER_ERRORS = {"invalid_grant"}

_STATE_CHARS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_")
# The agent gets a short link to the callback endpoint (?start=<id>), which redirects to the
# sign-in page: agents retype links, and a long random state does not always survive that.
_START_ALPHABET = "abcdefghijkmnpqrstuvwxyz23456789"
_START_LENGTH = 12


class SignInRequired(Exception):
    """The current user has to (finish) signing in; the message carries the link for them."""


class UserAuthError(Exception):
    """Per-user sign-in is misconfigured or Feishu rejected it."""

    def __init__(self, message: str, status: int | None = None, error: str | None = None):
        super().__init__(message)
        self.status = status
        self.error = error


def is_valid_state(state: str) -> bool:
    return 20 <= len(state) <= 64 and set(state) <= _STATE_CHARS


def signin_key(state: str) -> str:
    return f"signin/{state}"


def code_key(state: str) -> str:
    return f"signin/{state}.code"


def is_valid_start(start: str) -> bool:
    return len(start) == _START_LENGTH and set(start) <= set(_START_ALPHABET)


def start_key(start: str) -> str:
    return f"signin/go/{start}"


def scope(credentials: Mapping[str, Any]) -> str:
    """The scopes to request: the plugin's default, or the credential's override (plus offline_access)."""
    items = (credentials.get("scopes") or "").replace(",", " ").split() or SCOPE.split()
    if "offline_access" not in items:
        items.insert(0, "offline_access")
    return " ".join(dict.fromkeys(items))


def _user_key(credentials: Mapping[str, Any], user_id: str, name: str) -> str:
    # Scoped to the app (and region) so switching apps never reuses another app's tokens.
    digest = hashlib.sha256(
        f"{credentials.get('region') or 'feishu'}|{credentials.get('client_id', '')}|{user_id}".encode()
    ).hexdigest()
    return f"user/{digest}/{name}"


def _fernet(credentials: Mapping[str, Any]) -> Fernet:
    secret = (credentials.get("client_secret") or "").encode()
    info = f"dify-{PLUGIN}-per-user-token".encode()
    key = HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=info).derive(secret)
    return Fernet(base64.urlsafe_b64encode(key))


class UserTokenStore:
    """Encrypted per-user records in plugin storage (``session.storage``)."""

    def __init__(self, storage: Any, credentials: Mapping[str, Any], user_id: str):
        self._storage = storage
        self._credentials = credentials
        self._user_id = user_id
        self._fernet = _fernet(credentials)

    def load(self, name: str) -> dict[str, Any] | None:
        key = _user_key(self._credentials, self._user_id, name)
        if not self._storage.exist(key):
            return None
        try:
            return json.loads(self._fernet.decrypt(self._storage.get(key)))
        except (InvalidToken, ValueError):
            # Written with another App Secret: treat as signed out.
            self._storage.delete(key)
            return None

    def save(self, name: str, value: Mapping[str, Any]) -> None:
        key = _user_key(self._credentials, self._user_id, name)
        self._storage.set(key, self._fernet.encrypt(json.dumps(value).encode()))

    def delete(self, name: str) -> None:
        key = _user_key(self._credentials, self._user_id, name)
        if self._storage.exist(key):
            self._storage.delete(key)


class UserSignIn:
    """Get a Feishu user_access_token for one chat user, starting a sign-in when there is none."""

    def __init__(self, credentials: Mapping[str, Any], user_id: str | None, storage: Any):
        if not user_id:
            raise UserAuthError(
                "This credential uses per-user sign-in, but Dify did not say which user is calling the tool."
            )
        self.credentials = credentials
        self.region = credentials.get("region") or "feishu"
        region_hosts(self.region)
        self.storage = storage
        self.store = UserTokenStore(storage, credentials, user_id)
        self.scope = scope(credentials)
        self.redirect_uri = (credentials.get("redirect_uri") or "").strip()
        # Set when this call finished a sign-in: the account the user signed in with.
        self.just_signed_in: str | None = None
        if not self.redirect_uri:
            raise UserAuthError(
                f"Per-user sign-in needs the Sign-in Callback URL: create the plugin's '{PRODUCT} sign-in' "
                "endpoint and paste its URL into the credential."
            )

    def access_token(self) -> str:
        token = self.store.load("token")
        if token is None:
            token = self._finish_pending_sign_in()
        if token["expires_at"] - _EXPIRY_MARGIN > time.time():
            return token["access_token"]
        return self._refresh(token)

    def account(self) -> str | None:
        token = self.store.load("token")
        return token.get("account") if token else None

    def sign_out(self) -> bool:
        had_token = self.store.load("token") is not None
        pending = self.store.load("pending")
        if pending:
            self._forget_state(pending)
        self.store.delete("token")
        self.store.delete("pending")
        return had_token

    def expired(self) -> str:
        """Feishu rejected the access token (revoked, app disabled, user left): sign in again."""
        self.store.delete("token")
        return self._start_sign_in()

    # ── sign-in ───────────────────────────────────────────────────────

    def _finish_pending_sign_in(self) -> dict[str, Any]:
        pending = self.store.load("pending")
        if pending is None or pending["expires_at"] < time.time():
            if pending:
                self._forget_state(pending)
            raise SignInRequired(self._start_sign_in())

        callback = self._take_code(pending["state"])
        if callback is None:
            raise SignInRequired(
                "Sign-in has not been completed yet. Ask the user to open this exact link, sign in with their "
                f"{PRODUCT} account, then tell you when they are done:\n{pending['link']}"
            )
        self.store.delete("pending")
        self._forget_state(pending)
        if callback.get("error"):
            raise UserAuthError(f"{PRODUCT} sign-in failed: {callback['error']}. Ask the user to try again.")

        try:
            payload = self._token_request(
                {
                    "grant_type": "authorization_code",
                    "code": callback["code"],
                    "redirect_uri": self.redirect_uri,
                    "code_verifier": pending["verifier"],
                }
            )
        except UserAuthError as e:
            if e.error not in _START_OVER_ERRORS:
                raise
            # The code is redeemed only when the user is back in the chat, and it expires after about
            # 5 minutes (or was already used): start over with a link the agent can hand out at once.
            raise SignInRequired(self._start_sign_in(_EXPIRED_INTRO)) from e

        granted = set((payload.get("scope") or "").split())
        missing = [s for s in self.scope.split() if s != "offline_access" and s not in granted]
        if granted and missing:
            raise UserAuthError(
                "The sign-in did not grant every permission this plugin needs "
                f"({', '.join(missing)}). Enable these user-token scopes for the app in the {PRODUCT} developer "
                "console (and publish a new app version), then ask the user to sign in again."
            )
        account = self._account_name(payload["access_token"])
        self.just_signed_in = account or "an unknown account"
        return self._store_token(payload, account=account)

    def _account_name(self, access_token: str) -> str | None:
        """'Name <email>' of the signed-in account, so the user can spot a wrong account; best effort."""
        try:
            response = requests.get(
                userinfo_url(self.region), headers={"Authorization": f"Bearer {access_token}"}, timeout=15
            )
            data = (response.json() or {}).get("data") or {}
        except (requests.exceptions.RequestException, ValueError, AttributeError):
            return None
        name = data.get("name") or data.get("en_name")
        email = data.get("enterprise_email") or data.get("email")
        if name and email:
            return f"{name} <{email}>"
        return name or email

    def _start_sign_in(self, intro: str | None = None) -> str:
        state = secrets.token_urlsafe(32)
        verifier = secrets.token_urlsafe(64)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        url = f"{authorize_url(self.region)}?" + urllib.parse.urlencode(
            {
                "client_id": self.credentials.get("client_id", ""),
                "response_type": "code",
                "redirect_uri": self.redirect_uri,
                "scope": self.scope,
                "state": state,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                # Show the consent page even when the user agreed before, so newly added scopes are granted.
                "prompt": "consent",
            }
        )
        expires_at = time.time() + _PENDING_TTL
        start = "".join(secrets.choice(_START_ALPHABET) for _ in range(_START_LENGTH))
        link = f"{self.redirect_uri}{'&' if '?' in self.redirect_uri else '?'}start={start}"
        self.store.save(
            "pending", {"state": state, "verifier": verifier, "start": start, "link": link, "expires_at": expires_at}
        )
        # Lets the callback endpoint tell a link it issued from a forged or expired one.
        self.storage.set(signin_key(state), json.dumps({"expires_at": expires_at, "url": url}).encode())
        self.storage.set(start_key(start), json.dumps({"state": state}).encode())
        return (
            intro
            or (
                f"The user has not signed in to {PRODUCT} yet. Give them this exact link to sign in with their own "
                f"{PRODUCT} account (valid for 15 minutes), and call this tool again after they say they are done:\n"
            )
        ) + link

    def _take_code(self, state: str) -> dict[str, Any] | None:
        key = code_key(state)
        if not self.storage.exist(key):
            return None
        try:
            return json.loads(self.storage.get(key))
        except ValueError:
            return {"error": "the sign-in response could not be read"}

    def _forget_state(self, pending: Mapping[str, Any]) -> None:
        keys = [signin_key(pending["state"]), code_key(pending["state"])]
        if pending.get("start"):
            keys.append(start_key(pending["start"]))
        for key in keys:
            if self.storage.exist(key):
                self.storage.delete(key)

    # ── tokens ────────────────────────────────────────────────────────

    def _refresh(self, token: Mapping[str, Any]) -> str:
        refresh_token = token.get("refresh_token")
        if not refresh_token or token.get("refresh_expires_at", float("inf")) < time.time():
            self.store.delete("token")
            raise SignInRequired(self._start_sign_in())
        try:
            payload = self._token_request({"grant_type": "refresh_token", "refresh_token": refresh_token})
        except UserAuthError as e:
            if e.status not in (400, 401) and e.error not in _START_OVER_ERRORS:
                raise
            # Refresh tokens are single-use: a concurrent call of the same user may have just used it.
            # If so, its fresh token is in storage already.
            latest = self.store.load("token")
            if latest and latest.get("refresh_token") != refresh_token and latest["expires_at"] > time.time():
                return latest["access_token"]
            # Otherwise it was revoked, expired, or the user left the organization.
            self.store.delete("token")
            raise SignInRequired(self._start_sign_in()) from e
        return self._store_token(payload, account=token.get("account"))["access_token"]

    def _store_token(self, payload: Mapping[str, Any], account: str | None = None) -> dict[str, Any]:
        if not payload.get("access_token"):
            raise UserAuthError(f"{PRODUCT} returned no access token.")
        now = time.time()
        token = {
            "access_token": payload["access_token"],
            # Single-use: always keep the newest one. Absent when offline_access is not enabled for the app.
            "refresh_token": payload.get("refresh_token"),
            "expires_at": now + int(payload.get("expires_in", 7200)),
            "account": account,
        }
        if payload.get("refresh_token_expires_in"):
            token["refresh_expires_at"] = now + int(payload["refresh_token_expires_in"])
        self.store.save("token", token)
        return token

    def _token_request(self, data: dict[str, str]) -> dict[str, Any]:
        data |= {
            "client_id": self.credentials.get("client_id", ""),
            "client_secret": self.credentials.get("client_secret", ""),
        }
        return token_request(self.region, data)


def token_request(region: str | None, data: Mapping[str, str]) -> dict[str, Any]:
    """POST to Feishu's OAuth v2 token endpoint; non-success answers raise UserAuthError."""
    try:
        response = requests.post(
            token_url(region), json=dict(data), headers={"Content-Type": "application/json; charset=utf-8"}, timeout=30
        )
    except requests.exceptions.RequestException as e:
        raise UserAuthError(f"Could not reach {PRODUCT}: {e}") from e
    try:
        payload = response.json()
    except ValueError:
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    # Feishu answers errors with HTTP 4xx and/or a non-zero "code" plus OAuth "error"/"error_description".
    if response.status_code != 200 or payload.get("code", 0) != 0 or "error" in payload:
        detail = payload.get("error_description") or payload.get("msg") or payload.get("error") or response.text[:300]
        raise UserAuthError(
            f"{PRODUCT} sign-in failed ({response.status_code}, code {payload.get('code')}): {detail}",
            response.status_code,
            payload.get("error"),
        )
    return payload
