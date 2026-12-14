"""
Resolve the token the GitHub tools authenticate with: a personal or OAuth access
token as it is, or an installation token minted for a GitHub App.
"""

import hashlib
import re
import time
from collections.abc import Mapping
from datetime import datetime
from typing import Any

import jwt

from dify_plugin.errors.model import InvokeError

from .github_session import retrying_session

_API_DOMAIN = "https://api.github.com"
_APP_FIELDS = ("app_id", "app_installation_id", "app_private_key")
# Installation tokens live for an hour; stop using one this long before it expires.
_EXPIRY_MARGIN_SECONDS = 300
_PEM = re.compile(r"-----BEGIN ([A-Z ]+)-----(.*?)-----END \1-----", re.DOTALL)

# Installation tokens by a digest of the credentials they were minted from: (token, expiry).
_installation_tokens: dict[str, tuple[str, float]] = {}


def resolve_access_token(credentials: Mapping[str, Any]) -> str:
    """
    Return the token to send to GitHub.

    Raises:
        InvokeError: If the credentials are missing, incomplete or ambiguous, or GitHub refuses the App
    """
    access_token = _text(credentials, "access_tokens")
    app = {name: _text(credentials, name) for name in _APP_FIELDS}

    if not any(app.values()):
        if not access_token:
            raise InvokeError("GitHub credentials are required: an access token, or a GitHub App.")
        return access_token
    if access_token:
        raise InvokeError("Use either an access token or a GitHub App, not both.")
    missing = [name for name, value in app.items() if not value]
    if missing:
        raise InvokeError(f"GitHub App credentials are incomplete, missing: {', '.join(missing)}.")
    return _installation_token(app["app_id"], app["app_installation_id"], app["app_private_key"])


def is_github_app(credentials: Mapping[str, Any]) -> bool:
    return any(_text(credentials, name) for name in _APP_FIELDS)


def _text(credentials: Mapping[str, Any], name: str) -> str:
    return str(credentials.get(name) or "").strip()


def _installation_token(app_id: str, installation_id: str, private_key: str) -> str:
    if not re.fullmatch(r"[0-9]+", installation_id):
        raise InvokeError("The GitHub App installation ID must be a number.")

    key = hashlib.sha256("\0".join((app_id, installation_id, private_key)).encode()).hexdigest()
    cached = _installation_tokens.get(key)
    if cached and cached[1] - _EXPIRY_MARGIN_SECONDS > time.time():
        return cached[0]

    # Minting twice is harmless: each token stands on its own.
    response = retrying_session().post(
        f"{_API_DOMAIN}/app/installations/{installation_id}/access_tokens",
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {_app_jwt(app_id, private_key)}",
            "X-GitHub-Api-Version": "2022-11-28",
        },
        timeout=10,
    )
    if response.status_code != 201:
        try:
            message = response.json().get("message", "Unknown error")
        except ValueError:
            message = "Unknown error"
        raise InvokeError(f"GitHub App authentication failed: {response.status_code} {message}")

    data = response.json()
    expires_at = datetime.fromisoformat(data["expires_at"]).timestamp()
    _installation_tokens[key] = (data["token"], expires_at)
    return data["token"]


def _app_jwt(app_id: str, private_key: str) -> str:
    now = int(time.time())
    # Issued a minute ago, as GitHub recommends against clock drift; GitHub allows ten minutes at most.
    claims = {"iat": now - 60, "exp": now + 540, "iss": app_id}
    try:
        return jwt.encode(claims, _normalize_pem(private_key), algorithm="RS256")
    except (ValueError, TypeError, jwt.PyJWTError) as e:
        raise InvokeError("The GitHub App private key is not a valid RSA private key in PEM format.") from e


def _normalize_pem(private_key: str) -> str:
    """Restore the line breaks of a PEM key: Dify's single-line secret input drops them."""
    match = _PEM.search(private_key.replace("\\n", "\n"))
    if not match:
        raise ValueError("not a PEM key")
    label, body = match.groups()
    body = re.sub(r"\s+", "", body)
    lines = "\n".join(body[i : i + 64] for i in range(0, len(body), 64))
    return f"-----BEGIN {label}-----\n{lines}\n-----END {label}-----\n"
