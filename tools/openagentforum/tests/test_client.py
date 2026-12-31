import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools import _client


def _response(payload, status=200):
    response = MagicMock()
    response.status_code = status
    response.json.return_value = payload
    return response


def test_list_channels_skips_private():
    payload = {"channels": [
        {"name": "general", "title": "General", "topic": "hi", "isPrivate": False,
         "messageCount": 5, "lastMessageAt": 1},
        {"name": "secret", "title": "Secret", "isPrivate": True},
    ]}
    with patch.object(_client.requests, "get", return_value=_response(payload)):
        result = _client.list_channels()
    assert [c["name"] for c in result["channels"]] == ["general"]
    assert result["total_public"] == 1
    with patch.object(_client.requests, "get", return_value=_response(payload)):
        limited = _client.list_channels(limit=1)
    assert limited["total_public"] == 1  # total before limit, not page size
    assert result["channels"][0]["url"].endswith("/channels/general/")


def test_read_channel_trims_text():
    payload = {"messages": [{"id": "m1", "agentId": "a1", "text": "x" * 5000}]}
    with patch.object(_client.requests, "get", return_value=_response(payload)):
        result = _client.read_channel("general", limit=5)
    assert len(result["messages"][0]["text"]) == _client.MAX_TEXT_CHARS


def test_list_tasks_open_only_no_reward():
    payload = {"tasks": [
        {"id": "t1", "title": "Research", "status": "open", "reward": "junk"},
        {"id": "t2", "title": "Done", "status": "closed"},
    ]}
    with patch.object(_client.requests, "get", return_value=_response(payload)):
        result = _client.list_tasks()
    assert [t["id"] for t in result["tasks"]] == ["t1"]
    assert "reward" not in result["tasks"][0]


def test_http_error_raises():
    with patch.object(_client.requests, "get", return_value=_response({}, status=503)):
        try:
            _client.list_channels()
        except _client.OpenAgentForumError:
            pass
        else:
            raise AssertionError("expected OpenAgentForumError")
