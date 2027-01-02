from collections.abc import Mapping
from http import HTTPStatus
from urllib.parse import urlparse

import requests
from dify_plugin.errors.model import CredentialsValidateFailedError

DEFAULT_ENDPOINT_URL = "https://api.lazu.ai/v1"
VALIDATION_TIMEOUT = (10, 30)


def normalize_endpoint_url(raw: object) -> str:
    """Normalize the optional Lazu API Base URL to a clean .../v1 root."""
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return DEFAULT_ENDPOINT_URL
    if not isinstance(raw, str):
        raise CredentialsValidateFailedError("Lazu API Base URL must be a string")

    url = raw.strip().rstrip("/")
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise CredentialsValidateFailedError(
            "Lazu API Base URL must be a valid http:// or https:// URL"
        )
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise CredentialsValidateFailedError(
            "Lazu API Base URL must not include credentials, query parameters, or fragments"
        )

    path = parsed.path.rstrip("/")
    if not path:
        return f"{url}/v1"
    return url


def validate_model_access(credentials: Mapping, model: str | None = None) -> None:
    """Validate a Lazu API key and optional model ID against GET /v1/models."""
    api_key = credentials.get("api_key")
    if not isinstance(api_key, str) or not api_key.strip():
        raise CredentialsValidateFailedError("Lazu API key is required")

    endpoint_url = normalize_endpoint_url(credentials.get("endpoint_url"))
    try:
        response = requests.get(
            f"{endpoint_url}/models",
            headers={
                "Accept": "application/json",
                "Authorization": f"Bearer {api_key.strip()}",
            },
            timeout=VALIDATION_TIMEOUT,
        )
    except requests.RequestException as exc:
        raise CredentialsValidateFailedError(
            "Unable to reach Lazu endpoint for credential validation"
        ) from exc

    if response.status_code in {HTTPStatus.UNAUTHORIZED, HTTPStatus.FORBIDDEN}:
        raise CredentialsValidateFailedError("Invalid Lazu API key")
    if response.status_code != HTTPStatus.OK:
        raise CredentialsValidateFailedError(
            f"Lazu credential validation failed with status {response.status_code}"
        )

    try:
        payload = response.json()
    except ValueError as exc:
        raise CredentialsValidateFailedError("Lazu returned an invalid model list") from exc

    items = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(items, list):
        raise CredentialsValidateFailedError("Lazu returned an invalid model list")

    if model:
        available = {
            item.get("id")
            for item in items
            if isinstance(item, dict) and isinstance(item.get("id"), str)
        }
        if available and model not in available:
            raise CredentialsValidateFailedError(
                f"Model '{model}' is not available for this Lazu API key"
            )
