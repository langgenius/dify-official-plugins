import base64
import time
from typing import Any

import requests
from dify_plugin.errors.model import InvokeError

KLING_API_BASES = {
    "ai": "https://api-singapore.klingai.com/v1",
    "com": "https://api-beijing.klingai.com/v1",
}
POLL_INTERVAL_SECONDS = 5
MAX_POLL_ATTEMPTS = 120


def api_base(credentials: dict[str, Any]) -> str:
    domain = str(credentials.get("kling_domain") or "ai").strip().lower()
    return KLING_API_BASES.get(domain, KLING_API_BASES["ai"])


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
    """Execute one Kling REST request with redacted error reporting."""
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
        raise InvokeError(str(detail or f"Kling AI request failed with status {response.status_code}")[:400])

    if payload.get("code") not in (None, 0):
        raise InvokeError(str(payload.get("message") or f"Kling AI error code {payload.get('code')}")[:400])
    return payload


def submit_and_poll(
    credentials: dict[str, Any],
    endpoint: str,
    body: dict[str, Any],
    result_key: str,
    poll_interval: int = POLL_INTERVAL_SECONDS,
    max_attempts: int = MAX_POLL_ATTEMPTS,
) -> tuple[bytes, str]:
    """Submit a Kling async task, poll until completion, and download the primary media URL."""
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
            raise InvokeError(str(task.get("task_status_msg") or "Kling AI generation failed.")[:400])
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
