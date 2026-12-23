import re
from typing import Any

import httpx

BASE_URL = "https://api.exa.ai"


class ExaError(Exception):
    """An Exa request failed."""


def post(credentials: dict[str, Any], path: str, payload: dict[str, Any]) -> dict[str, Any]:
    key = credentials.get("exa_api_key")
    if not isinstance(key, str) or not key.strip():
        raise ExaError("An Exa API key is required.")
    key = key.strip()
    if not re.fullmatch(r"[!-~]+", key):
        raise ExaError("Invalid Exa API key format.")
    headers = {
        "x-api-key": key,
        "x-exa-integration": "dify-official-plugin",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    try:
        response = httpx.post(BASE_URL + path, headers=headers, json=payload, timeout=110)
    except httpx.TimeoutException:
        raise ExaError(f"Exa {path} timed out.") from None
    except httpx.RequestError as exc:
        raise ExaError(f"Exa {path} network error ({type(exc).__name__}).") from None

    status = response.status_code
    if status in (401, 403):
        raise ExaError(f"Exa HTTP {status}. Check your API key and access permissions.")
    try:
        data = response.json()
    except ValueError:
        data = None
    if not 200 <= status < 300:
        error = data if isinstance(data, dict) else {}
        detail = error.get("error") or error.get("message") or response.reason_phrase
        if isinstance(detail, dict):
            detail = detail.get("message") or response.reason_phrase
        raise ExaError(f"Exa {path} HTTP {status}. {str(detail).replace(key, '[redacted]')[:500]}")
    if not isinstance(data, dict):
        raise ExaError(f"Exa {path} returned an invalid JSON response.")
    return data


def split_list(value: str | None) -> list[str]:
    return [part.strip() for part in re.split(r"[,\r\n]", value or "") if part.strip()]


def query_payload(params: dict[str, Any]) -> dict[str, Any]:
    query = (params.get("query") or "").strip()
    if not query:
        raise ValueError("A nonempty query is required.")
    payload = {"query": query}
    location = (params.get("user_location") or "").strip()
    if location:
        if not re.fullmatch("[a-zA-Z]{2}", location):
            raise ValueError("user_location must be a two-letter country code such as US.")
        payload["userLocation"] = location.upper()
    return payload


def integer(value: Any, name: str, minimum: int, maximum: int) -> int:
    try:
        number = float(value)
    except (TypeError, ValueError):
        number = None
    if number is None or not number.is_integer() or not minimum <= number <= maximum:
        raise ValueError(f"{name} must be an integer from {minimum} to {maximum}.")
    return int(number)


def content_options(params: dict[str, Any], *, search: bool) -> dict[str, Any]:
    options = {
        "highlights": params.get("highlights", True),
        "text": params.get("text", not search),
    }
    if params.get("summary"):
        options["summary"] = {}
    age = params.get("max_age_hours")
    if age not in (None, ""):
        options["maxAgeHours"] = integer(age, "max_age_hours", -1, 720)
    return options
