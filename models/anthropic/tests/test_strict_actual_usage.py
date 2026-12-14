"""Exercise raw Messages JSON and SSE through the pinned Anthropic SDK."""

import json
import logging
from decimal import Decimal
from pathlib import Path
from unittest.mock import Mock

import anthropic
import httpx2
import pytest
import yaml
from dify_plugin.entities.model import AIModelEntity
from dify_plugin.entities.model.message import UserPromptMessage
from dify_plugin.errors.model import InvokeBadRequestError, InvokeConnectionError

from models.llm import llm
from models.llm._strict_usage import MISSING_USAGE_MESSAGE, STRICT_ACTUAL_USAGE_KEY

MODEL = "claude-sonnet-4-6"
SECRET = "mock-private-api-key"
ABSENT = object()
VALID = {"input_tokens": 10, "output_tokens": 7}
STOP = {"type": "message_stop"}


def message(usage=VALID):
    body = {
        "id": "msg_test",
        "model": MODEL,
        "type": "message",
        "role": "assistant",
        "content": [{"type": "text", "text": "hello"}],
        "stop_reason": "end_turn",
    }
    if usage is not ABSENT:
        body["usage"] = usage
    return body


def events(start=VALID, delta=None):
    end = {"type": "message_delta", "delta": {"stop_reason": "end_turn"}}
    if delta is not ABSENT:
        end["usage"] = {"output_tokens": 7} if delta is None else delta
    return [
        {
            "type": "message_start",
            "message": {**message(start), "content": [], "stop_reason": None},
        },
        {
            "type": "content_block_start",
            "index": 0,
            "content_block": {"type": "text", "text": ""},
        },
        {
            "type": "content_block_delta",
            "index": 0,
            "delta": {"type": "text_delta", "text": "hello"},
        },
        {"type": "content_block_stop", "index": 0},
        end,
        STOP,
    ]


class EventStream(httpx2.SyncByteStream):
    def __init__(self, frames):
        self.frames = frames
        self.closed = False

    def __iter__(self):
        for frame in self.frames:
            if isinstance(frame, Exception):
                raise frame
            kind = frame["type"] if isinstance(frame, dict) else "message_delta"
            yield f"event: {kind}\ndata: {json.dumps(frame)}\n\n".encode()

    def close(self):
        self.closed = True


@pytest.fixture
def wire(monkeypatch):
    requests = []
    reply = {}

    def handle(request):
        requests.append(request)
        if "events" in reply:
            reply["stream"] = EventStream(reply["events"])
            return httpx2.Response(
                200,
                headers={"content-type": "text/event-stream"},
                stream=reply["stream"],
            )
        return httpx2.Response(reply.get("status", 200), json=reply["body"])

    with anthropic.Anthropic(
        api_key=SECRET,
        http_client=httpx2.Client(
            transport=httpx2.MockTransport(handle), trust_env=False
        ),
        max_retries=0,
    ) as client:
        count = Mock(side_effect=AssertionError("unexpected count_tokens"))
        monkeypatch.setattr(client.messages, "count_tokens", count)
        factory = Mock(return_value=client)
        monkeypatch.setattr(llm, "Anthropic", factory)
        yield reply, requests, count, factory
        if count.side_effect:
            count.assert_not_called()


def invoke(wire, response, flag=True, model=MODEL, **params):
    reply, _, _, _ = wire
    stream = isinstance(response, list)
    reply["events" if stream else "body"] = response
    schema = Path(__file__).parents[1] / "models/llm" / f"{model}.yaml"
    provider = llm.AnthropicLargeLanguageModel(
        [AIModelEntity.model_validate(yaml.safe_load(schema.read_text()))]
    )
    credentials = {"anthropic_api_key": SECRET}
    if flag is not ABSENT:
        credentials[STRICT_ACTUAL_USAGE_KEY] = flag
    return list(
        provider.invoke(
            model=model,
            credentials=credentials,
            prompt_messages=[UserPromptMessage(content="hello")],
            model_parameters={"max_tokens": 64, **params},
            stream=stream,
        )
    )


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("flag", [True, "true"])
@pytest.mark.parametrize(
    ("counts", "expected"),
    [
        (VALID, (10, 7)),
        ({"input_tokens": 0, "output_tokens": 0}, (0, 0)),
        (
            {**VALID, "cache_creation_input_tokens": 11, "cache_read_input_tokens": 19},
            (24, 7),
        ),
        (
            {
                **VALID,
                "cache_creation_input_tokens": 12,
                "cache_read_input_tokens": 30,
                "cache_creation": {
                    "ephemeral_5m_input_tokens": 8,
                    "ephemeral_1h_input_tokens": 4,
                },
            },
            (31, 7),
        ),
    ],
)
def test_actual_usage_and_request_boundary(
    wire, caplog, stream, flag, counts, expected
):
    response = (
        events(counts, {"output_tokens": counts["output_tokens"]})
        if stream
        else message(counts)
    )
    with caplog.at_level(logging.DEBUG):
        chunks = invoke(wire, response, flag)
    assert "".join(c.delta.message.content for c in chunks) == "hello"
    assert all(c.delta.usage is None for c in chunks[:-1])
    usage = chunks[-1].delta.usage
    assert (usage.prompt_tokens, usage.completion_tokens) == expected
    assert usage.total_tokens == sum(expected)
    _, requests, _, factory = wire
    assert len(requests) == 1
    assert requests[0].url.path == "/v1/messages"
    assert json.loads(requests[0].content)["max_tokens"] == 64
    assert STRICT_ACTUAL_USAGE_KEY not in str(factory.call_args)
    assert STRICT_ACTUAL_USAGE_KEY not in str(requests[0].headers)
    assert STRICT_ACTUAL_USAGE_KEY not in requests[0].content.decode()
    assert STRICT_ACTUAL_USAGE_KEY not in caplog.text
    assert SECRET not in caplog.text


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("bad", [-1, 0.0, True, False, "0", [], {}])
@pytest.mark.parametrize(
    "field",
    [
        "input_tokens",
        "output_tokens",
        "cache_read_input_tokens",
        "cache_creation_input_tokens",
        "ephemeral_5m_input_tokens",
        "ephemeral_1h_input_tokens",
    ],
)
def test_invalid_wire_count_is_never_coerced_or_estimated(wire, stream, bad, field):
    broken = {**VALID, field: bad}
    if field.startswith("ephemeral_"):
        broken = {**VALID, "cache_creation": {field: bad}}
    if stream:
        response = (
            events(delta=broken) if field == "output_tokens" else events(start=broken)
        )
        chunks = invoke(wire, response)
        assert chunks[-1].delta.finish_reason == "end_turn"
        assert chunks[-1].delta.usage is None
    else:
        with pytest.raises(InvokeBadRequestError, match=MISSING_USAGE_MESSAGE):
            invoke(wire, message(broken))


@pytest.mark.parametrize(
    "field",
    ["cache_creation_input_tokens", "cache_read_input_tokens", "cache_creation"],
)
def test_nullable_cache_fields_are_unreported(wire, field):
    final = invoke(wire, message({**VALID, field: None}))[-1].delta
    assert (final.usage.prompt_tokens, final.usage.completion_tokens) == (10, 7)


def test_nullable_delta_preserves_start_counts_and_cache_breakdown(wire):
    start = {
        **VALID,
        "cache_creation_input_tokens": 12,
        "cache_read_input_tokens": 30,
        "cache_creation": {
            "ephemeral_5m_input_tokens": 8,
            "ephemeral_1h_input_tokens": 4,
        },
    }
    delta = {
        "input_tokens": None,
        "cache_creation_input_tokens": None,
        "cache_read_input_tokens": None,
        "output_tokens": 15,
    }
    final = invoke(wire, events(start, delta))[-1].delta
    assert (final.usage.prompt_tokens, final.usage.completion_tokens) == (31, 15)


@pytest.mark.parametrize(
    "usage",
    [
        ABSENT,
        None,
        {},
        [],
        {"input_tokens": 2},
        {"output_tokens": 1},
        {**VALID, "input_tokens": None},
        {**VALID, "output_tokens": None},
        {**VALID, "cache_creation": {"ephemeral_5m_input_tokens": None}},
        {**VALID, "cache_creation": {"ephemeral_1h_input_tokens": None}},
    ],
)
def test_incomplete_blocking_usage(wire, usage):
    with pytest.raises(InvokeBadRequestError, match=MISSING_USAGE_MESSAGE):
        invoke(wire, message(usage))


@pytest.mark.parametrize(
    "response",
    [
        [STOP],
        events()[1:],
        events()[:-2] + [STOP],
        events(start=ABSENT),
        events(start=None),
        events(start={}),
        events(start={"output_tokens": 10}),
        events(start={**VALID, "input_tokens": None}),
        events(delta={"output_tokens": None}),
        events(delta=ABSENT),
        events(delta={}),
        events(delta={"input_tokens": 10}),
        events(delta={"output_tokens": 0, "input_tokens": False}),
        events()[:-1] + events(delta={})[-2:],
        events()[:-1] + [{**events()[-2], "usage": None}, STOP],
    ],
)
def test_stream_requires_valid_start_and_final_delta(wire, response):
    chunks = invoke(wire, response)
    assert chunks[-1].delta.finish_reason
    assert chunks[-1].model_dump(mode="json")["delta"]["usage"] is None
    assert all(c.delta.usage is None for c in chunks)


def test_stream_cumulative_counts_override_start_including_explicit_zero(wire):
    start = {**VALID, "cache_read_input_tokens": 100, "cache_creation_input_tokens": 88}
    delta = {k: 0 for k in start}
    response = events(start, delta)
    chunks = invoke(wire, response + [STOP])
    assert len(chunks) == 2
    assert chunks[-1].delta.usage.total_tokens == 0


def test_input_only_start_and_signed_thinking_replay(wire):
    response = events({"input_tokens": 4})
    response[1]["content_block"] = {"type": "thinking", "thinking": "", "signature": ""}
    response[2]["delta"] = {"type": "thinking_delta", "thinking": "summary"}
    response.insert(
        3,
        {
            "type": "content_block_delta",
            "index": 0,
            "delta": {"type": "signature_delta", "signature": "signed"},
        },
    )
    final = invoke(wire, response)[-1].delta
    assert final.usage.total_tokens == 11
    assert final.message.opaque_body["anthropic_content"][0]["signature"] == "signed"


@pytest.mark.parametrize("stream", [False, True])
def test_special_pricing_still_reports_effective_prompt_tokens(wire, stream):
    counts = {
        **VALID,
        "cache_creation_input_tokens": 4,
        "cache_read_input_tokens": 40,
        "speed": "fast",
    }
    chunks = invoke(
        wire, events(counts) if stream else message(counts), model="claude-fable-5-2"
    )
    usage = chunks[-1].delta.usage
    assert usage.prompt_tokens == 16
    assert usage.total_tokens == 23
    assert usage.prompt_price == Decimal("0.000256")


@pytest.mark.parametrize("stream", [False, True])
def test_one_hour_writes_without_breakdown_use_requested_ttl(wire, stream):
    counts = {**VALID, "cache_creation_input_tokens": 11}
    chunks = invoke(
        wire,
        events(counts) if stream else message(counts),
        model="claude-opus-4-8",
        prompt_caching_ttl="1h",
    )
    assert chunks[-1].delta.usage.prompt_tokens == 32


def test_interrupted_stream_is_not_a_completion(wire):
    with pytest.raises(InvokeConnectionError):
        invoke(wire, events()[:-1])


@pytest.mark.parametrize(
    "error", [httpx2.ReadError, httpx2.ReadTimeout, httpx2.RemoteProtocolError]
)
def test_private_http_error_at_stream_creation(wire, monkeypatch, error):
    client = wire[3].return_value
    monkeypatch.setattr(
        client.messages.with_raw_response,
        "create",
        Mock(side_effect=error(f"{SECRET} {STRICT_ACTUAL_USAGE_KEY}")),
    )
    with pytest.raises(InvokeConnectionError) as exc:
        invoke(wire, events())
    assert SECRET not in str(exc.value)
    assert STRICT_ACTUAL_USAGE_KEY not in str(exc.value)
    assert exc.value.__suppress_context__


@pytest.mark.parametrize(
    "frames",
    [
        *[
            events()[:3] + [error(f"{SECRET} {STRICT_ACTUAL_USAGE_KEY}")]
            for error in (
                httpx2.ReadError,
                httpx2.ReadTimeout,
                httpx2.RemoteProtocolError,
            )
        ],
        [[]],
        [{"type": "message_start", "message": "bad"}],
        [events()[0], {"type": "message_delta", "usage": {"output_tokens": 5}}],
        [*events()[:2], {"type": "content_block_delta", "index": 0}],
        [*events()[:2], {**events()[2], "index": 9}],
        [
            events()[0],
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {
                    "type": "tool_use",
                    "id": "tool-1",
                    "name": "lookup",
                    "input": {},
                },
            },
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {
                    "type": "input_json_delta",
                    "partial_json": f"!{SECRET} {STRICT_ACTUAL_USAGE_KEY}",
                },
            },
        ],
    ],
    ids=[
        "read",
        "timeout",
        "protocol",
        "array",
        "message",
        "missing_message_delta",
        "missing_block_delta",
        "index",
        "tool_json",
    ],
)
def test_stream_failures_are_sanitized_and_closed(wire, caplog, frames):
    with caplog.at_level(logging.DEBUG), pytest.raises(InvokeConnectionError) as exc:
        invoke(wire, frames)
    assert str(exc.value) == "Anthropic stream failed"
    assert exc.value.__suppress_context__
    assert wire[0]["stream"].closed
    for private in (SECRET, STRICT_ACTUAL_USAGE_KEY):
        assert private not in str(exc.value) + caplog.text


@pytest.mark.parametrize("flag", [ABSENT, False, "false", 1, "True", None])
def test_legacy_count_fallback_and_stream_snapshots(wire, flag):
    _, _, count, _ = wire
    count.side_effect = None
    count.return_value.input_tokens = 13
    assert invoke(wire, message(None), flag)[-1].delta.usage.total_tokens == 26
    assert count.call_count == 2
    assert invoke(wire, events()[:-2] + [STOP], flag)[-1].delta.usage.total_tokens == 17


def test_upstream_error_does_not_echo_credentials(wire, caplog):
    wire[0]["status"] = 400
    with caplog.at_level(logging.DEBUG), pytest.raises(InvokeBadRequestError) as exc:
        invoke(wire, {"error": {"message": f"{SECRET} {STRICT_ACTUAL_USAGE_KEY}"}})
    for private in (SECRET, STRICT_ACTUAL_USAGE_KEY):
        assert private not in str(exc.value)
        assert private not in caplog.text


def test_private_parameters_never_reach_sdk_or_debug_log(wire, caplog):
    reply, requests, _, _ = wire
    reply["body"] = message()
    provider = llm.AnthropicLargeLanguageModel()
    with caplog.at_level(logging.DEBUG):
        provider._invoke(
            MODEL,
            {STRICT_ACTUAL_USAGE_KEY: True, "anthropic_api_key": SECRET},
            [UserPromptMessage(content="test")],
            {
                "max_tokens": 32,
                STRICT_ACTUAL_USAGE_KEY: True,
                "extra_headers": {STRICT_ACTUAL_USAGE_KEY: "true"},
                "extra_body": {STRICT_ACTUAL_USAGE_KEY: "true", "temperature": 0.5},
            },
            stream=False,
        )
    assert json.loads(requests[0].content)["temperature"] == 0.5
    assert STRICT_ACTUAL_USAGE_KEY not in requests[0].content.decode()
    assert STRICT_ACTUAL_USAGE_KEY not in str(requests[0].headers)
    assert SECRET not in caplog.text
    assert STRICT_ACTUAL_USAGE_KEY not in caplog.text
