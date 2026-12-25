import base64
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import requests
from tools.utils import (
    DEFAULT_REQUEST_TIMEOUT,
    _parse_doc_parsing_result,
    _response_data,
)

SELF_HOSTED_VL_MODEL = "PaddleOCR-VL-1.8-self-hosted"
LAYOUT_PARSING_PATH = "/layout-parsing"


def get_self_hosted_config(credentials: dict[str, Any]) -> tuple[str, dict[str, str]]:
    url = credentials.get("self_hosted_vl_url")
    if not isinstance(url, str) or not url.strip():
        raise RuntimeError("Configure the Self-hosted PaddleOCR-VL URL to use this model.")
    parsed = urlsplit(url.strip())
    if (
        parsed.scheme not in ("http", "https")
        or not parsed.hostname
        or parsed.username is not None
        or parsed.query
        or parsed.fragment
    ):
        raise RuntimeError("The Self-hosted PaddleOCR-VL URL must be an HTTP or HTTPS service URL.")
    path = parsed.path.rstrip("/").removesuffix(LAYOUT_PARSING_PATH)
    base_url = parsed._replace(path=path).geturl()

    token = (credentials.get("self_hosted_vl_token") or "").strip()
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    return base_url, headers


def check_self_hosted_service(base_url: str, headers: dict[str, str]) -> None:
    response = requests.get(
        f"{base_url}/health", headers=headers, timeout=10, allow_redirects=False
    )
    _response_data(response, operation="Self-hosted PaddleOCR-VL health check")


def call_self_hosted_vl(
    base_url: str,
    headers: dict[str, str],
    file_input: str,
    file_type: int | None,
    options: dict[str, Any],
) -> dict[str, Any]:
    if not file_input.startswith(("http://", "https://")):
        content = Path(file_input).read_bytes()
        if file_type is None:
            file_type = 0 if content.startswith(b"%PDF-") else 1
        file_input = base64.b64encode(content).decode("ascii")

    payload = {**options, "file": file_input}
    if file_type is not None:
        payload["fileType"] = file_type
    response = requests.post(
        f"{base_url}{LAYOUT_PARSING_PATH}",
        json=payload,
        headers=headers,
        timeout=DEFAULT_REQUEST_TIMEOUT,
        allow_redirects=False,
    )
    result = _response_data(response, operation="Self-hosted PaddleOCR-VL parsing")
    log_id = result.get("logId")
    if not isinstance(log_id, str) or not log_id:
        raise RuntimeError("Self-hosted PaddleOCR-VL response is missing logId.")
    return _parse_doc_parsing_result(log_id, [result])
