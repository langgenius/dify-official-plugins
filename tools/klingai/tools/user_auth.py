"""
"Each user signs in" mode: every chat user authenticates with their own Kling AI account
via OAuth 2.1 Authorization Code + PKCE (S256) and RFC 7591 Dynamic Client Registration (DCR).

1. The first time a chat user runs a Kling AI tool, no token exists for ``runtime.user_id``.
   If no static ``oauth_client_id`` is configured, this module registers a public PKCE client
   via ``POST /auth/register`` (``client_name: "Dify"``), creates a random ``state`` + ``S256``
   PKCE verifier, and returns a short link (``.../klingai/callback?start=...``) in ``SignInRequired``.
2. The browser visits the short link, gets redirected to Kling's authorization endpoint
   (``kling.ai/auth/authorize`` or ``klingai.com/auth/authorize``) with ``resource`` set to
   ``.../mcp/plugin``, consents, and returns to ``/klingai/callback`` which stores the
   authorization code under ``state``.
3. On the user's next turn, the tool exchanges the authorization code with ``code_verifier``
   and ``resource`` for an OAuth access token (+ refresh token), stores it encrypted per user
   in ``session.storage``, and calls Kling AI's official MCP endpoint (``/mcp/plugin``).
"""

import base64
import hashlib
import hmac
import json
import secrets
import time
import urllib.parse
from dataclasses import dataclass
from typing import Any, Mapping

import requests

DEFAULT_SCOPE = "generation.create generation.read account.credit.read"
DEFAULT_CLIENT_NAME = "Dify"

_PENDING_TTL = 15 * 60
_EXPIRY_MARGIN = 120

_STATE_CHARS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_")
_START_ALPHABET = "abcdefghijkmnpqrstuvwxyz23456789"
_START_LENGTH = 12

_EXPIRED_INTRO = (
    "The sign-in expired before it was finished in chat. Open this new Kling AI sign-in link "
    "(valid for 15 minutes), complete authorization, then reply to continue:\n"
)


@dataclass(frozen=True)
class KlingRegionEndpoints:
    domain: str
    label: str
    api_base: str
    authorize_url: str
    token_url: str
    register_url: str
    mcp_url: str
    resource: str


KLING_REGIONS: dict[str, KlingRegionEndpoints] = {
    "ai": KlingRegionEndpoints(
        domain="ai",
        label="Global (kling.ai)",
        api_base="https://api-singapore.klingai.com/v1",
        authorize_url="https://kling.ai/auth/authorize",
        token_url="https://kling.ai/auth/token",
        register_url="https://kling.ai/auth/register",
        mcp_url="https://kling.ai/mcp/plugin",
        resource="https://kling.ai/mcp/plugin",
    ),
    "com": KlingRegionEndpoints(
        domain="com",
        label="China Mainland (klingai.com)",
        api_base="https://api-beijing.klingai.com/v1",
        authorize_url="https://klingai.com/auth/authorize",
        token_url="https://klingai.com/auth/token",
        register_url="https://klingai.com/auth/register",
        mcp_url="https://klingai.com/mcp/plugin",
        resource="https://klingai.com/mcp/plugin",
    ),
}


class SignInRequired(Exception):
    """The current chat user must complete (or retry) Kling AI OAuth sign-in."""


class UserAuthError(Exception):
    """Per-user OAuth is misconfigured or rejected by Kling AI."""

    def __init__(self, message: str, status: int | None = None, error: str | None = None):
        super().__init__(message)
        self.status = status
        self.error = error


def get_region(credentials: Mapping[str, Any]) -> KlingRegionEndpoints:
    domain = str(credentials.get("kling_domain") or "ai").strip().lower()
    return KLING_REGIONS.get(domain, KLING_REGIONS["ai"])


def resolve_auth_mode(credentials: Mapping[str, Any]) -> str:
    """Resolve auth mode cleanly while staying 100% compatible with v0.0.1 API-key configs."""
    explicit = str(credentials.get("auth_mode") or "").strip().lower()
    if explicit in {"api_key", "per_user", "oauth_token"}:
        return explicit
    if str(credentials.get("kling_api_key") or "").strip():
        return "api_key"
    if str(credentials.get("oauth_access_token") or "").strip():
        return "oauth_token"
    if str(credentials.get("oauth_redirect_uri") or "").strip():
        return "per_user"
    return "api_key"


def is_per_user(credentials: Mapping[str, Any]) -> bool:
    return resolve_auth_mode(credentials) == "per_user"


def is_valid_redirect_uri(uri: str) -> bool:
    parsed = urllib.parse.urlparse(uri)
    if parsed.scheme == "https" and bool(parsed.netloc):
        return True
    if parsed.scheme == "http" and parsed.hostname in {"localhost", "127.0.0.1"}:
        return True
    return False


def is_valid_state(state: str) -> bool:
    return 20 <= len(state) <= 96 and set(state) <= _STATE_CHARS


def signin_key(state: str) -> str:
    return f"signin/{state}"


def code_key(state: str) -> str:
    return f"signin/{state}.code"


def is_valid_start(start: str) -> bool:
    return len(start) == _START_LENGTH and set(start) <= set(_START_ALPHABET)


def start_key(start: str) -> str:
    return f"signin/go/{start}"


def _dcr_cache_key(domain: str, redirect_uri: str) -> str:
    digest = hashlib.sha256(f"{domain}|{redirect_uri}".encode()).hexdigest()
    return f"dcr/{digest}"


def _user_key(credentials: Mapping[str, Any], user_id: str, name: str) -> str:
    domain = get_region(credentials).domain
    redirect_uri = str(credentials.get("oauth_redirect_uri") or "").strip()
    client_id = str(credentials.get("oauth_client_id") or "").strip()
    digest = hashlib.sha256(f"{domain}|{client_id}|{redirect_uri}|{user_id}".encode()).hexdigest()
    return f"user/{digest}/{name}"


def _derive_seal_keys(credentials: Mapping[str, Any], user_id: str) -> tuple[bytes, bytes]:
    domain = get_region(credentials).domain
    redirect_uri = str(credentials.get("oauth_redirect_uri") or "").strip()
    client_id = str(credentials.get("oauth_client_id") or "").strip()
    material = f"dify-klingai|{domain}|{client_id}|{redirect_uri}|{user_id}".encode()
    enc_key = hashlib.sha256(b"enc|" + material).digest()
    mac_key = hashlib.sha256(b"mac|" + material).digest()
    return enc_key, mac_key


def _keystream(enc_key: bytes, nonce: bytes, length: int) -> bytes:
    blocks: list[bytes] = []
    counter = 0
    total = 0
    while total < length:
        block = hashlib.sha256(enc_key + nonce + counter.to_bytes(8, "big")).digest()
        blocks.append(block)
        total += len(block)
        counter += 1
    return b"".join(blocks)[:length]


def _seal(enc_key: bytes, mac_key: bytes, data: Mapping[str, Any]) -> bytes:
    plaintext = json.dumps(data, separators=(",", ":")).encode("utf-8")
    nonce = secrets.token_bytes(16)
    stream = _keystream(enc_key, nonce, len(plaintext))
    ciphertext = bytes(a ^ b for a, b in zip(plaintext, stream))
    tag = hmac.new(mac_key, nonce + ciphertext, hashlib.sha256).digest()
    return b"v1" + nonce + tag + ciphertext


def _unseal(enc_key: bytes, mac_key: bytes, blob: bytes) -> dict[str, Any] | None:
    if not isinstance(blob, (bytes, bytearray)) or len(blob) < 2 + 16 + 32 or blob[:2] != b"v1":
        return None
    nonce = bytes(blob[2:18])
    tag = bytes(blob[18:50])
    ciphertext = bytes(blob[50:])
    expected = hmac.new(mac_key, nonce + ciphertext, hashlib.sha256).digest()
    if not hmac.compare_digest(tag, expected):
        return None
    stream = _keystream(enc_key, nonce, len(ciphertext))
    plaintext = bytes(a ^ b for a, b in zip(ciphertext, stream))
    try:
        parsed = json.loads(plaintext.decode("utf-8"))
        return parsed if isinstance(parsed, dict) else None
    except (UnicodeDecodeError, ValueError):
        return None


class UserTokenStore:
    """Authenticated per-user records inside Dify's isolated plugin ``session.storage``."""

    def __init__(self, storage: Any, credentials: Mapping[str, Any], user_id: str):
        self._storage = storage
        self._credentials = credentials
        self._user_id = user_id
        self._enc_key, self._mac_key = _derive_seal_keys(credentials, user_id)

    def load(self, name: str) -> dict[str, Any] | None:
        key = _user_key(self._credentials, self._user_id, name)
        if not self._storage.exist(key):
            return None
        record = _unseal(self._enc_key, self._mac_key, self._storage.get(key))
        if record is None:
            self._storage.delete(key)
            return None
        return record

    def save(self, name: str, value: Mapping[str, Any]) -> None:
        key = _user_key(self._credentials, self._user_id, name)
        self._storage.set(key, _seal(self._enc_key, self._mac_key, value))

    def delete(self, name: str) -> None:
        key = _user_key(self._credentials, self._user_id, name)
        if self._storage.exist(key):
            self._storage.delete(key)


class UserSignIn:
    """Per-user OAuth 2.1 + S256 PKCE + auto-DCR token lifecycle for Kling AI MCP."""

    def __init__(self, credentials: Mapping[str, Any], user_id: str | None, storage: Any):
        if not user_id:
            raise UserAuthError(
                "Per-user OAuth sign-in requires Dify runtime user_id, which was not provided."
            )
        if storage is None:
            raise UserAuthError(
                "Per-user OAuth sign-in requires Dify session storage."
            )
        self.credentials = credentials
        self.user_id = user_id
        self.storage = storage
        self.region = get_region(credentials)
        self.scope = DEFAULT_SCOPE
        self.redirect_uri = str(credentials.get("oauth_redirect_uri") or "").strip()
        if not self.redirect_uri:
            raise UserAuthError(
                "Per-user OAuth sign-in needs the Sign-in Callback URL: create this plugin's "
                "'Kling AI sign-in' endpoint and paste its /klingai/callback URL into the provider settings."
            )
        if not is_valid_redirect_uri(self.redirect_uri):
            raise UserAuthError(
                "Sign-in Callback URL must be an https:// URL (or http://localhost for local development)."
            )
        self.store = UserTokenStore(storage, credentials, user_id)
        self.just_signed_in = False

    def access_token(self) -> str:
        token = self.store.load("token")
        if token is None:
            token = self._finish_pending_sign_in()
        if token["expires_at"] - _EXPIRY_MARGIN > time.time():
            return token["access_token"]
        return self._refresh(token)

    def refresh_or_restart(self) -> str:
        """Called after MCP returns HTTP 401: try silent refresh, otherwise issue a new sign-in link."""
        token = self.store.load("token")
        if token and token.get("refresh_token"):
            return self._refresh(token)
        self.store.delete("token")
        raise SignInRequired(self._start_sign_in())

    def sign_out(self) -> bool:
        had_token = self.store.load("token") is not None
        pending = self.store.load("pending")
        if pending:
            self._forget_state(pending)
        self.store.delete("token")
        self.store.delete("pending")
        return had_token

    def _ensure_client_id(self) -> str:
        configured = str(self.credentials.get("oauth_client_id") or "").strip()
        if configured:
            return configured
        cache_key = _dcr_cache_key(self.region.domain, self.redirect_uri)
        if self.storage.exist(cache_key):
            try:
                cached = json.loads(self.storage.get(cache_key))
                if isinstance(cached, dict) and cached.get("client_id"):
                    return str(cached["client_id"])
            except (ValueError, TypeError):
                self.storage.delete(cache_key)

        body = {
            "client_name": DEFAULT_CLIENT_NAME,
            "redirect_uris": [self.redirect_uri],
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "token_endpoint_auth_method": "none",
            "scope": self.scope,
        }
        try:
            response = requests.post(self.region.register_url, json=body, timeout=30)
        except requests.RequestException as exc:
            raise UserAuthError(f"Could not reach Kling AI OAuth registration endpoint: {type(exc).__name__}") from exc
        try:
            payload = response.json()
        except ValueError:
            payload = {}
        client_id = str(payload.get("client_id") or "").strip() if isinstance(payload, dict) else ""
        if not response.ok or not client_id:
            detail = (
                payload.get("error_description") or payload.get("error") or response.text[:250]
                if isinstance(payload, dict)
                else response.text[:250]
            )
            raise UserAuthError(
                f"Kling AI dynamic client registration failed ({response.status_code}): {detail}",
                status=response.status_code,
            )
        self.storage.set(cache_key, json.dumps({"client_id": client_id}).encode())
        return client_id

    def _clear_dcr_cache(self) -> None:
        if str(self.credentials.get("oauth_client_id") or "").strip():
            return
        cache_key = _dcr_cache_key(self.region.domain, self.redirect_uri)
        if self.storage.exist(cache_key):
            self.storage.delete(cache_key)

    def _start_sign_in(self, intro: str | None = None) -> str:
        client_id = self._ensure_client_id()
        state = secrets.token_urlsafe(32)
        verifier = secrets.token_urlsafe(64)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        url = f"{self.region.authorize_url}?" + urllib.parse.urlencode(
            {
                "client_id": client_id,
                "response_type": "code",
                "redirect_uri": self.redirect_uri,
                "scope": self.scope,
                "state": state,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "resource": self.region.resource,
            }
        )
        expires_at = time.time() + _PENDING_TTL
        start = "".join(secrets.choice(_START_ALPHABET) for _ in range(_START_LENGTH))
        link = f"{self.redirect_uri}{'&' if '?' in self.redirect_uri else '?'}start={start}"
        self.store.save(
            "pending",
            {
                "state": state,
                "verifier": verifier,
                "client_id": client_id,
                "start": start,
                "link": link,
                "expires_at": expires_at,
            },
        )
        self.storage.set(
            signin_key(state),
            json.dumps({"expires_at": expires_at, "url": url, "label": self.region.label}).encode(),
        )
        self.storage.set(start_key(start), json.dumps({"state": state}).encode())
        prefix = intro or (
            f"Please sign in to your Kling AI {self.region.label} account to continue. "
            "Open this exact link (valid for 15 minutes), approve access, then tell me when you are done:\n"
        )
        return prefix + link

    def _finish_pending_sign_in(self) -> dict[str, Any]:
        pending = self.store.load("pending")
        if pending is None or pending["expires_at"] < time.time():
            if pending:
                self._forget_state(pending)
            raise SignInRequired(self._start_sign_in())

        callback = self._take_code(pending["state"])
        if callback is None:
            raise SignInRequired(
                f"Sign-in to Kling AI ({self.region.label}) is not complete yet. "
                "Open this exact link, authorize access, then tell me when you are done:\n"
                f"{pending['link']}"
            )
        self.store.delete("pending")
        self._forget_state(pending)
        if callback.get("error"):
            raise UserAuthError(f"Kling AI sign-in failed: {callback['error']}. Please try again.")

        client_id = str(pending.get("client_id") or self._ensure_client_id())
        try:
            payload = self._token_request(
                {
                    "grant_type": "authorization_code",
                    "client_id": client_id,
                    "code": callback["code"],
                    "redirect_uri": self.redirect_uri,
                    "code_verifier": pending["verifier"],
                    "resource": self.region.resource,
                }
            )
        except UserAuthError as exc:
            if exc.error == "invalid_client":
                self._clear_dcr_cache()
            if exc.error in {"invalid_grant", "invalid_client"}:
                raise SignInRequired(self._start_sign_in(_EXPIRED_INTRO)) from exc
            raise

        self.just_signed_in = True
        return self._store_token(payload, client_id=client_id)

    def _refresh(self, token: Mapping[str, Any]) -> str:
        refresh_token = token.get("refresh_token")
        if not refresh_token:
            self.store.delete("token")
            raise SignInRequired(self._start_sign_in())
        client_id = str(token.get("client_id") or self._ensure_client_id())
        try:
            payload = self._token_request(
                {
                    "grant_type": "refresh_token",
                    "client_id": client_id,
                    "refresh_token": str(refresh_token),
                    "resource": self.region.resource,
                }
            )
        except UserAuthError as exc:
            if exc.error == "invalid_client":
                self._clear_dcr_cache()
            if exc.status not in (400, 401):
                raise
            self.store.delete("token")
            raise SignInRequired(self._start_sign_in()) from exc
        return self._store_token(payload, client_id=client_id, previous_refresh_token=str(refresh_token))[
            "access_token"
        ]

    def _store_token(
        self,
        payload: Mapping[str, Any],
        client_id: str,
        previous_refresh_token: str | None = None,
    ) -> dict[str, Any]:
        access_token = str(payload.get("access_token") or "").strip()
        if not access_token:
            raise UserAuthError("Kling AI OAuth token endpoint returned no access_token.")
        expires_in = payload.get("expires_in", 3600)
        try:
            ttl = max(60, int(expires_in))
        except (TypeError, ValueError):
            ttl = 3600
        record = {
            "access_token": access_token,
            "refresh_token": payload.get("refresh_token") or previous_refresh_token,
            "expires_at": time.time() + ttl,
            "client_id": client_id,
        }
        self.store.save("token", record)
        return record

    def _token_request(self, data: dict[str, str]) -> dict[str, Any]:
        try:
            response = requests.post(self.region.token_url, data=data, timeout=30)
        except requests.RequestException as exc:
            raise UserAuthError(f"Could not reach Kling AI token endpoint: {type(exc).__name__}") from exc
        try:
            payload = response.json()
        except ValueError:
            payload = {}
        if response.status_code != 200 or not isinstance(payload, dict):
            detail = (
                payload.get("error_description") or payload.get("error") or response.text[:250]
                if isinstance(payload, dict)
                else response.text[:250]
            )
            err_code = payload.get("error") if isinstance(payload, dict) else None
            raise UserAuthError(
                f"Kling AI OAuth token exchange failed ({response.status_code}): {detail}",
                status=response.status_code,
                error=str(err_code) if err_code else None,
            )
        return payload

    def _take_code(self, state: str) -> dict[str, Any] | None:
        key = code_key(state)
        if not self.storage.exist(key):
            return None
        try:
            parsed = json.loads(self.storage.get(key))
            return parsed if isinstance(parsed, dict) else {"error": "unreadable callback payload"}
        except ValueError:
            return {"error": "unreadable callback payload"}

    def _forget_state(self, pending: Mapping[str, Any]) -> None:
        keys = [signin_key(pending["state"]), code_key(pending["state"])]
        if pending.get("start"):
            keys.append(start_key(pending["start"]))
        for key in keys:
            if self.storage.exist(key):
                self.storage.delete(key)
