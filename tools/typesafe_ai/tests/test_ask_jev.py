"""The tool against a real HTTP server on localhost."""

import json
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread
from typing import Any

import pytest
from dify_plugin.errors.tool import ToolProviderCredentialValidationError

from provider.typesafe_ai import TypeSafeAIProvider
from tools.ask_jev import AskJevTool

KEY = "test-key"
QUESTIONS = {
    "urgent": {"type": "noul", "instructions": "紧急吗？"},
    "topic": {"type": "choice", "criteria": {"billing": None, "bug": "Broken"}},
}
REPLY = {
    "answers": {
        "urgent": {"type": "noul", "noul": 0.91},
        "topic": {"type": "choice", "choice": "bug", "confidence": 0.8, "new_field": [1]},
    },
    "usage": {"input_tokens": 12, "output_tokens": 2},
    "model": "jev-1.13.0",
}


class Jev:
    def __init__(self) -> None:
        self.status = 200
        self.reply: Any = REPLY
        self.requests: list[dict[str, Any]] = []
        self.base_url = ""

    def credentials(self, **other: str) -> dict[str, str]:
        return {"api_key": KEY, "base_url": self.base_url, **other}


@pytest.fixture
def jev() -> Iterator[Jev]:
    fake = Jev()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = self.rfile.read(int(self.headers["Content-Length"]))
            fake.requests.append(
                {"path": self.path, "key": self.headers["Authorization"], "body": json.loads(body)}
            )
            text = fake.reply if isinstance(fake.reply, str) else json.dumps(fake.reply)
            self.send_response(fake.status)
            self.end_headers()
            self.wfile.write(text.encode())

        def log_message(self, *_: Any) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    Thread(target=server.serve_forever, daemon=True).start()
    fake.base_url = f"http://127.0.0.1:{server.server_port}/v1"
    yield fake
    server.shutdown()
    server.server_close()


def run(credentials: dict[str, str], **parameters: Any) -> tuple[Any, dict[str, Any]]:
    """The JSON and the output variables of one call."""
    tool = AskJevTool.from_credentials(credentials)
    messages = list(tool.invoke({"state": "text", "questions": QUESTIONS, **parameters}))
    out = [m.message for m in messages]
    return out[0].json_object, {m.variable_name: m.variable_value for m in out[1:]}


def test_sends_the_questions_and_returns_every_answer_unchanged(jev: Jev) -> None:
    result, variables = run(jev.credentials())
    assert result == REPLY
    assert variables == REPLY
    assert jev.requests == [
        {
            "path": "/v1/systemone",
            "key": f"Bearer {KEY}",
            "body": {"model": "jev-latest", "state": "text", "questions": QUESTIONS},
        }
    ]


@pytest.mark.parametrize(
    ("state", "sent"),
    [
        ({"path": "a.ts"}, {"path": "a.ts"}),
        ('{"path": "a.ts"}', {"path": "a.ts"}),
        ('["a"]', ["a"]),
        ("42", "42"),
        ("{not json", "{not json"),
    ],
)
def test_state(jev: Jev, state: Any, sent: Any) -> None:
    run(jev.credentials(), state=state)
    assert jev.requests[0]["body"]["state"] == sent


def test_questions_as_text_keep_their_order(jev: Jev) -> None:
    run(jev.credentials(), questions=json.dumps(QUESTIONS), model=" jev-1.13.0 ")
    assert json.dumps(jev.requests[0]["body"]["questions"]) == json.dumps(QUESTIONS)
    assert jev.requests[0]["body"]["model"] == "jev-1.13.0"


@pytest.mark.parametrize(
    ("parameters", "message"),
    [
        ({"state": ""}, "state is empty"),
        ({"questions": {}}, "one entry per question"),
        ({"questions": "{"}, "not valid JSON"),
        ({"questions": {"a": "Is it?"}}, "questions.a must be"),
    ],
)
def test_bad_input_is_not_sent(jev: Jev, parameters: dict[str, Any], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        run(jev.credentials(), **parameters)
    assert jev.requests == []


@pytest.mark.parametrize(
    ("status", "reply", "message"),
    [
        (400, {"detail": "too long"}, "answered 400: .*too long"),
        (429, "slow down", "answered 429: slow down"),
        (503, "", "answered 503"),
        (200, "<html>", "not JSON"),
        (200, [], "no answers"),
        (200, {"answers": {"urgent": {"type": "noul", "noul": 1}}}, "unanswered: topic"),
    ],
)
def test_a_failure_is_raised_once(jev: Jev, status: int, reply: Any, message: str) -> None:
    jev.status, jev.reply = status, reply
    with pytest.raises(Exception, match=message) as e:
        run(jev.credentials())
    assert len(jev.requests) == 1
    assert KEY not in str(e.value)


def test_no_connection_and_bad_addresses_are_explained() -> None:
    for base_url in ("http://127.0.0.1:1/v1", "nonsense", "http://[bad"):
        with pytest.raises(Exception, match="Could not reach Jev"):
            run({"api_key": KEY, "base_url": base_url})


def test_credentials(jev: Jev) -> None:
    jev.reply = {"answers": {"greeting": {"type": "noul", "noul": 0.99}}}
    TypeSafeAIProvider().validate_credentials(jev.credentials(base_url=f"{jev.base_url}/ "))
    assert jev.requests[0]["path"] == "/v1/systemone"
    jev.status = 401
    with pytest.raises(ToolProviderCredentialValidationError, match="answered 401"):
        TypeSafeAIProvider().validate_credentials(jev.credentials())
    for key in ("", "  ", "密钥", "a\nb"):
        with pytest.raises(ToolProviderCredentialValidationError, match="API key"):
            TypeSafeAIProvider().validate_credentials(jev.credentials(api_key=key))
