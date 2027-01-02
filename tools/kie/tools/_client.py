from __future__ import annotations

import json
import time
from typing import Any

import requests

DEFAULT_KIE_API_BASE = "https://api.kie.ai"
USER_AGENT = "dify-plugin-kie/0.0.1"


def redact_secret(text: str, secret: str) -> str:
    if not secret or len(secret) < 4:
        return text
    return text.replace(secret, "***")


def resolve_credentials(credentials: dict[str, Any]) -> tuple[str, str]:
    api_key = str(credentials.get("kie_api_key") or "").strip()
    if not api_key:
        raise ValueError("Kie AI API Key is required. Generate one at https://kie.ai/api-key")
    api_base = str(credentials.get("kie_api_base") or DEFAULT_KIE_API_BASE).strip().rstrip("/")
    if not api_base.startswith(("https://", "http://")):
        raise ValueError("API Base URL must start with https:// or http://")
    return api_key, api_base


def _headers(api_key: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "User-Agent": USER_AGENT,
    }


def validate_kie_credentials(
    credentials: dict[str, Any],
    *,
    session: requests.Session | None = None,
    timeout: float = 15.0,
) -> float:
    api_key, api_base = resolve_credentials(credentials)
    http = session or requests
    try:
        resp = http.get(
            f"{api_base}/api/v1/chat/credit",
            headers=_headers(api_key),
            timeout=timeout,
        )
    except requests.RequestException as exc:
        raise ValueError(f"Failed to reach Kie AI API: {redact_secret(str(exc), api_key)}") from exc

    try:
        payload = resp.json()
    except ValueError as exc:
        raise ValueError(f"Unexpected non-JSON response from Kie AI (HTTP {resp.status_code}).") from exc

    code = payload.get("code", resp.status_code)
    if resp.status_code in (401, 403) or code in (401, 403):
        raise ValueError("Invalid Kie AI API Key (authentication rejected).")
    if not resp.ok or code != 200:
        msg = redact_secret(str(payload.get("msg") or f"HTTP {resp.status_code}"), api_key)
        raise ValueError(f"Kie AI credential check failed ({code}): {msg}")

    try:
        return float(payload.get("data") or 0.0)
    except (TypeError, ValueError):
        return 0.0


def extract_result_urls(task_data: dict[str, Any]) -> list[str]:
    """Extract media URLs across Image, Video, and Suno Music recordInfo payloads."""
    for field in ("response", "resultJson"):
        raw = task_data.get(field)
        if not raw:
            continue
        obj = raw
        if isinstance(raw, str):
            try:
                obj = json.loads(raw)
            except ValueError:
                continue
        if not isinstance(obj, dict):
            continue

        for list_key in ("resultUrls", "result_urls"):
            val = obj.get(list_key)
            if isinstance(val, list):
                urls = [str(u).strip() for u in val if isinstance(u, str) and str(u).strip()]
                if urls:
                    return urls

        data_field = obj.get("data")
        if isinstance(data_field, list):
            track_urls = []
            for item in data_field:
                if isinstance(item, dict):
                    u = item.get("audio_url") or item.get("stream_audio_url") or item.get("video_url")
                    if isinstance(u, str) and u.strip():
                        track_urls.append(u.strip())
            if track_urls:
                return track_urls
        elif isinstance(data_field, dict):
            for nested_key in ("resultUrls", "result_urls", "origin_urls"):
                nested_val = data_field.get(nested_key)
                if isinstance(nested_val, list):
                    urls = [str(u).strip() for u in nested_val if isinstance(u, str) and str(u).strip()]
                    if urls:
                        return urls

        for single_key in ("resultUrl", "video_url", "audio_url"):
            single_val = obj.get(single_key)
            if isinstance(single_val, str) and single_val.strip():
                return [single_val.strip()]
    return []


def create_task(
    credentials: dict[str, Any],
    *,
    model: str,
    task_input: dict[str, Any],
    callback_url: str | None = None,
    session: requests.Session | None = None,
    timeout: float = 30.0,
) -> str:
    api_key, api_base = resolve_credentials(credentials)
    http = session or requests
    body: dict[str, Any] = {"model": model, "input": task_input}
    if callback_url:
        body["callBackUrl"] = callback_url

    try:
        resp = http.post(
            f"{api_base}/api/v1/jobs/createTask",
            headers=_headers(api_key),
            json=body,
            timeout=timeout,
        )
    except requests.RequestException as exc:
        raise RuntimeError(f"Kie AI task submission failed: {redact_secret(str(exc), api_key)}") from exc

    try:
        payload = resp.json()
    except ValueError as exc:
        raise RuntimeError(f"Non-JSON response from Kie AI createTask (HTTP {resp.status_code}).") from exc

    code = payload.get("code", resp.status_code)
    if not resp.ok or code != 200:
        msg = redact_secret(str(payload.get("msg") or payload), api_key)
        raise RuntimeError(f"Kie AI createTask error ({code}): {msg}")

    data = payload.get("data") or {}
    task_id = str(data.get("taskId") or "").strip()
    if not task_id:
        raise RuntimeError("Kie AI createTask did not return a taskId.")
    return task_id


def poll_task(
    credentials: dict[str, Any],
    *,
    task_id: str,
    max_wait_seconds: float = 300.0,
    poll_interval_seconds: float = 2.5,
    session: requests.Session | None = None,
    sleep_fn: Any = time.sleep,
) -> dict[str, Any]:
    api_key, api_base = resolve_credentials(credentials)
    http = session or requests
    deadline = time.monotonic() + max(1.0, float(max_wait_seconds))

    while True:
        try:
            resp = http.get(
                f"{api_base}/api/v1/jobs/recordInfo",
                params={"taskId": task_id},
                headers=_headers(api_key),
                timeout=30.0,
            )
        except requests.RequestException as exc:
            raise RuntimeError(f"Kie AI status check failed: {redact_secret(str(exc), api_key)}") from exc

        try:
            payload = resp.json()
        except ValueError as exc:
            raise RuntimeError(f"Non-JSON response from Kie AI recordInfo (HTTP {resp.status_code}).") from exc

        code = payload.get("code", resp.status_code)
        if not resp.ok or code != 200:
            msg = redact_secret(str(payload.get("msg") or payload), api_key)
            raise RuntimeError(f"Kie AI recordInfo error ({code}): {msg}")

        data = payload.get("data") or {}
        state = str(data.get("state") or "").strip().lower()
        if state == "success":
            urls = extract_result_urls(data)
            return {
                "task_id": task_id,
                "state": "success",
                "urls": urls,
                "raw": data,
            }
        if state in ("fail", "failed"):
            fail_msg = redact_secret(
                str(data.get("failMsg") or data.get("failCode") or "Task failed upstream."),
                api_key,
            )
            raise RuntimeError(f"Kie AI task {task_id} failed: {fail_msg}")

        if time.monotonic() >= deadline:
            raise TimeoutError(
                f"Timed out waiting for Kie AI task {task_id} (last state: {state or 'generating'})."
            )
        sleep_fn(poll_interval_seconds)


def download_media(
    url: str,
    *,
    session: requests.Session | None = None,
    timeout: float = 60.0,
) -> tuple[bytes, str]:
    http = session or requests
    resp = http.get(url, headers={"User-Agent": USER_AGENT}, timeout=timeout)
    resp.raise_for_status()
    content_type = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
    return resp.content, content_type
