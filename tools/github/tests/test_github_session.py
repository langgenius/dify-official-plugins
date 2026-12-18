"""What is sent again when the connection to GitHub breaks, and what is not."""

import importlib
import inspect
import io
import ssl
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import urllib3

from dify_plugin import Tool
from dify_plugin.entities.tool import ToolInvokeMessage
from tools.github_session import retrying_session

PARAMETERS = {
    "owner": "o",
    "repo": "r",
    "username": "u",
    "query": "q",
    "path": "p",
    "paths": "p",
    "numbers": "7",
    "pull_number": 7,
    "issue_number": 7,
    "title": "t",
    "body": "b",
    "head": "h",
    "base": "main",
    "event": "COMMENT",
}
WRITES = {
    "github_create_pull",
    "github_create_pull_review",
    "github_issue_comment",
    "github_merge_pull",
    "github_update_pull",
}
TOOLS = sorted(p.stem for p in (Path(__file__).parent.parent / "tools").glob("github_*.yaml"))


@pytest.fixture(autouse=True)
def _no_waiting():
    with patch("urllib3.util.retry.time.sleep"):
        yield


@pytest.fixture(autouse=True)
def _no_proxy(monkeypatch):
    monkeypatch.setenv("NO_PROXY", "*")


def broken():
    """Every new connection is cut during the TLS handshake."""
    return patch.object(
        urllib3.connection.HTTPSConnection, "connect", side_effect=ssl.SSLEOFError(8, "EOF occurred")
    )


@pytest.mark.parametrize("name", TOOLS)
def test_only_reads_are_sent_again(name):
    module = importlib.import_module(f"tools.{name}")
    (tool_class,) = (
        c for _, c in inspect.getmembers(module, inspect.isclass) if issubclass(c, Tool) and c is not Tool
    )
    tool = tool_class.__new__(tool_class)
    tool.runtime = SimpleNamespace(credentials={"access_tokens": "t"})
    tool.response_type = ToolInvokeMessage

    with broken() as connect:
        try:
            said = next(iter(tool._invoke(PARAMETERS))).message.text
        except Exception as e:
            said = str(e)

    assert "EOF occurred" in said
    # It first asks, once, for more than it needs.
    extra = name == "github_path_contributors"
    assert connect.call_count == (1 if name in WRITES else 4 + extra)


def replies(*statuses, headers=None):
    """GitHub's answers in order, as urllib3 gets them."""
    return patch.object(
        urllib3.connectionpool.HTTPSConnectionPool,
        "_make_request",
        side_effect=[
            urllib3.HTTPResponse(body=io.BytesIO(b"{}"), status=s, headers=headers, preload_content=False) for s in statuses
        ],
    )


@pytest.mark.parametrize(
    ("statuses", "last"),
    [
        ((200,), 200),
        ((502, 503, 200), 200),
        ((503, 503, 503, 503), 503),
        ((404,), 404),
    ],
)
def test_a_gateway_error_is_asked_again_and_other_answers_are_not(statuses, last):
    with replies(*statuses) as sent:
        assert retrying_session().get("https://api.github.com/x").status_code == last
    assert sent.call_count == len(statuses)


def test_a_rate_limit_is_reported_not_waited_out():
    with replies(429, headers={"Retry-After": "60"}) as sent:
        assert retrying_session().get("https://api.github.com/x").status_code == 429
    assert sent.call_count == 1
