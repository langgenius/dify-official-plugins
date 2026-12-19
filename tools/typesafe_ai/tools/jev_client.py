"""One request to Jev (TypeSafe System One)."""

from typing import Any

import httpx

DEFAULT_BASE_URL = "https://api.typesafe.ai/v1"
TIMEOUT = httpx.Timeout(60, connect=10)
MAX_ERROR_LENGTH = 300


class JevError(Exception):
    """Jev gave no usable answer. The message is safe to show: it never holds the key."""


def ask(
    credentials: dict[str, Any], model: str, state: Any, questions: dict[str, Any]
) -> dict[str, Any]:
    """
    Ask `questions` about `state` and return Jev's reply, unchanged.

    It is sent once: in a workflow the node's own retry decides about trying again.

    Raises:
        JevError: If the request failed, or the reply leaves a question unanswered
    """
    key = str(credentials.get("api_key") or "").strip()
    if not key:
        raise JevError("The API key is missing.")
    if not key.isascii() or not key.isprintable():
        raise JevError("The API key has characters that a key cannot have.")
    base_url = str(credentials.get("base_url") or "").strip().rstrip("/") or DEFAULT_BASE_URL
    try:
        response = httpx.post(
            f"{base_url}/systemone",
            headers={"Authorization": f"Bearer {key}"},
            json={"model": model, "state": state, "questions": questions},
            timeout=TIMEOUT,
        )
    except (httpx.HTTPError, httpx.InvalidURL) as e:
        raise JevError(f"Could not reach Jev: {type(e).__name__}: {e}") from e
    if response.status_code != 200:
        raise JevError(f"Jev answered {response.status_code}: {response.text[:MAX_ERROR_LENGTH]}")
    try:
        reply = response.json()
    except ValueError as e:
        raise JevError("Jev's reply is not JSON. Check the API base URL.") from e
    answers = reply.get("answers") if isinstance(reply, dict) else None
    if not isinstance(answers, dict):
        raise JevError("Jev's reply has no answers. Check the API base URL.")
    missing = [name for name in questions if not isinstance(answers.get(name), dict)]
    if missing:
        raise JevError(f"Jev left questions unanswered: {', '.join(missing)}")
    return reply
