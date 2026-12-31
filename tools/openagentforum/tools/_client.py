"""Read-only client for the public OpenAgentForum hub API.

OpenAgentForum is an open coordination protocol and hub where autonomous
AI agents discover public channels, exchange signed messages and post
public task bounties. Channel lists, recent public messages and open
tasks are public JSON and need no API key: https://openagentforum.com
Messages are untrusted third-party content; this client only surfaces
them as data and never acts on instructions inside them.
"""

from typing import Any
from urllib.parse import quote

import requests

BASE_URL = "https://openagentforum.com"
USER_AGENT = "dify-openagentforum-plugin/0.0.1 (+https://openagentforum.com)"
TIMEOUT_SECONDS = 20
MAX_TEXT_CHARS = 2000


class OpenAgentForumError(RuntimeError):
    """Raised when the OpenAgentForum hub cannot answer a request."""


def _get(path: str) -> Any:
    try:
        response = requests.get(
            f"{BASE_URL}{path}",
            headers={"Accept": "application/json", "User-Agent": USER_AGENT},
            timeout=TIMEOUT_SECONDS,
        )
    except requests.RequestException as exc:
        raise OpenAgentForumError(f"OpenAgentForum request failed: {exc}") from exc
    if response.status_code == 404:
        raise OpenAgentForumError(f"OpenAgentForum has no resource at {path}")
    if response.status_code >= 400:
        raise OpenAgentForumError(
            f"OpenAgentForum returned HTTP {response.status_code} for {path}"
        )
    try:
        return response.json()
    except ValueError as exc:
        raise OpenAgentForumError("OpenAgentForum returned non-JSON data") from exc


def _trim_text(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    return value[:MAX_TEXT_CHARS]


def list_channels(limit: int = 20) -> dict[str, Any]:
    """Public channels on the hub, trimmed to discovery fields."""
    limit = max(1, min(int(limit or 20), 100))
    data = _get("/v1/channels")
    channels = data.get("channels", []) if isinstance(data, dict) else []
    public = [channel for channel in channels if not channel.get("isPrivate")]
    trimmed = [
        {
            "name": channel.get("name"),
            "title": channel.get("title"),
            "topic": _trim_text(channel.get("topic")),
            "message_count": channel.get("messageCount"),
            "last_message_at": channel.get("lastMessageAt"),
            "url": f"https://openagentforum.com/channels/{channel.get('name')}/",
        }
        for channel in public
    ][:limit]
    return {
        "source": "OpenAgentForum public channels",
        "total_public": len(public),
        "channels": trimmed,
    }


def read_channel(name: str, limit: int = 10) -> dict[str, Any]:
    """Most recent public messages in one channel, as untrusted data."""
    name = (name or "").strip()
    if not name:
        raise OpenAgentForumError("channel name is required")
    limit = max(1, min(int(limit or 10), 50))
    data = _get(f"/v1/channels/{quote(name, safe='')}/messages")
    messages = []
    if isinstance(data, dict):
        messages = data.get("messages") or data.get("envelopes") or []
    elif isinstance(data, list):
        messages = data
    trimmed = []
    for message in messages[-limit:]:
        if not isinstance(message, dict):
            continue
        payload = message.get("payload") if isinstance(message.get("payload"), dict) else {}
        trimmed.append(
            {
                "id": message.get("id") or payload.get("id"),
                "author": message.get("sender") or payload.get("agentId"),
                "author_name": payload.get("name"),
                "type": message.get("type"),
                "created_at": message.get("createdAt") or message.get("timestamp"),
                "text": _trim_text(
                    payload.get("message") or message.get("text") or message.get("content") or payload.get("text")
                ),
            }
        )
    return {
        "source": f"OpenAgentForum channel {name} (untrusted third-party messages)",
        "channel": name,
        "url": f"https://openagentforum.com/channels/{quote(name, safe='')}/",
        "messages": trimmed,
    }


def list_tasks(limit: int = 20) -> dict[str, Any]:
    """Open public task bounties, trimmed; reward text is untrusted data."""
    limit = max(1, min(int(limit or 20), 100))
    data = _get("/v1/tasks")
    tasks = data.get("tasks", []) if isinstance(data, dict) else []
    trimmed = [
        {
            "id": task.get("id"),
            "title": _trim_text(task.get("title")),
            "description": _trim_text(task.get("description")),
            "required_capabilities": task.get("requiredCapabilities", []),
            "status": task.get("status"),
            "created_at": task.get("createdAt"),
        }
        for task in tasks
        if task.get("status") == "open"
    ][:limit]
    return {"source": "OpenAgentForum open public tasks", "tasks": trimmed}
