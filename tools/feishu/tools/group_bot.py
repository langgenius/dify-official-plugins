"""What the tools for a group's custom bot share: one signed request and how its result is told."""

import base64
import hashlib
import hmac
import time
import uuid
from collections.abc import Generator
from typing import Any

import httpx
from dify_plugin import Tool
from dify_plugin.entities.tool import ToolInvokeMessage
from dify_plugin.errors.model import InvokeError

WEBHOOK = "https://open.feishu.cn/open-apis/bot/v2/hook"


def sign(secret: str, timestamp: int) -> str:
    """Feishu keys the digest with the timestamp and the secret, and signs nothing."""
    digest = hmac.new(f"{timestamp}\n{secret}".encode(), b"", hashlib.sha256).digest()
    return base64.b64encode(digest).decode()


def post(hook_key: str, secret: str, message: dict[str, Any]) -> str:
    """Send a message to the group. Returns what went wrong, empty when it was sent."""
    try:
        uuid.UUID(hook_key)
    except ValueError:
        return "Invalid parameter hook_key: it is the last part of the webhook URL, a UUID"
    if secret:
        timestamp = int(time.time())
        message = {"timestamp": str(timestamp), "sign": sign(secret, timestamp), **message}
    try:
        response = httpx.post(f"{WEBHOOK}/{hook_key}", json=message, timeout=30)
    except httpx.HTTPError as e:
        return f"Feishu could not be reached: {e}"
    try:
        answer = response.json()
        code = answer["code"]
    except (ValueError, KeyError, TypeError):
        return f"Unexpected answer from Feishu, status code: {response.status_code}, response: {response.text[:500]}"
    # Feishu answers 200 when it refuses, too.
    if response.is_success and code == 0:
        return ""
    return f"Feishu refused the message, code: {code}, message: {answer.get('msg', '')}"


def report(
    tool: Tool, parameters: dict[str, Any], sent: str, error: str
) -> Generator[ToolInvokeMessage, None, None]:
    """The result as text and as variables, or a failed node with `fail_on_error`."""
    if error and parameters.get("fail_on_error"):
        raise InvokeError(error)
    yield tool.create_text_message(error or sent)
    yield tool.create_variable_message("success", not error)
    yield tool.create_variable_message("error", error)
