"""Raw JSON and SSE through requests.Response and the real Dify model entrypoint."""

import io
import json
import logging
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
import requests
import yaml
from dify_plugin import OAICompatLargeLanguageModel
from dify_plugin.entities.model import AIModelEntity
from dify_plugin.entities.model.message import PromptMessageTool, UserPromptMessage
from dify_plugin.errors.model import (
    InvokeAuthorizationError,
    InvokeBadRequestError,
    InvokeConnectionError,
    InvokeRateLimitError,
    InvokeServerUnavailableError,
)

from models.llm._strict_usage import MISSING_USAGE_MESSAGE, STRICT_ACTUAL_USAGE_KEY
from models.llm.llm import XAILargeLanguageModel

MODEL = "grok-4.6"
ROOT = Path(__file__).resolve().parents[1] / "models/llm"
ABSENT = object()
SECRET = "mock-private-api-key"
USAGE = {"prompt_tokens": 13, "completion_tokens": 7}
ZERO = {"prompt_tokens": 0, "completion_tokens": 0}
CONTENT = {"choices": [{"delta": {"content": "你好"}, "finish_reason": None}]}
FINISH = {"choices": [{"delta": {}, "finish_reason": "stop"}]}


@pytest.fixture
def model():
    schema = yaml.safe_load((ROOT / f"{MODEL}.yaml").read_text())
    return XAILargeLanguageModel([AIModelEntity.model_validate(schema)])


@pytest.fixture
def wire(monkeypatch):
    response = requests.Response()
    response.status_code = 200
    response.encoding = "ISO-8859-1"
    response.close = Mock(wraps=response.close)
    post = Mock(return_value=response)
    monkeypatch.setattr(requests, "post", post)

    def send(payload, status=200):
        response.status_code = status
        if isinstance(payload, list):
            payload = (
                ": keep-alive\n\n"
                + "".join(
                    f"data: {json.dumps(e, ensure_ascii=False)}\n\n" for e in payload
                )
                + "data: [DONE]\n\n"
            )
        if not isinstance(payload, str):
            payload = json.dumps(payload, ensure_ascii=False)
        response.raw = io.BytesIO(payload.encode())

    return send, post, response


def invoke(model, stream, flag=True, credentials=None, tools=None, **params):
    creds = {"api_key": SECRET, "endpoint_url": "", **(credentials or {})}
    if flag is not ABSENT:
        creds[STRICT_ACTUAL_USAGE_KEY] = flag
    return model.invoke(
        MODEL,
        creds,
        [UserPromptMessage(content="hi")],
        model_parameters={"max_tokens": 128, **params},
        tools=tools,
        stop=["END"],
        user="user-1",
        stream=stream,
    )


def payload(usage, stream):
    fields = {} if usage is ABSENT else {"usage": usage}
    if stream:
        return [CONTENT, FINISH, {"choices": [], **fields}]
    return {
        "choices": [{"message": {"content": "你好"}, "finish_reason": "stop"}],
        **fields,
    }


@pytest.fixture
def no_estimates(model, monkeypatch):
    spies = []
    for name in (
        "get_num_tokens",
        "_num_tokens_from_string",
        "_num_tokens_from_messages",
        "_get_num_tokens_by_gpt2",
        "_create_final_llm_result_chunk",
    ):
        spy = Mock(side_effect=AssertionError(f"Unexpected fallback: {name}"))
        monkeypatch.setattr(model, name, spy)
        spies.append(spy)
    yield
    for spy in spies:
        spy.assert_not_called()


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("flag", [True, "true"])
@pytest.mark.parametrize("usage", [USAGE, ZERO])
def test_usage_and_request_boundary(
    model, wire, no_estimates, caplog, stream, flag, usage
):
    send, post, response = wire
    send(payload(usage, stream))
    extra = {"X-Trace": "trace", STRICT_ACTUAL_USAGE_KEY: "true"}
    credentials = {
        "extra_headers": extra,
        "endpoint_model_name": "alias",
        "endpoint_url": "https://proxy.example/custom/",
    }
    with caplog.at_level(logging.DEBUG):
        chunks = list(invoke(model, stream, flag, credentials=credentials))
    post.assert_called_once()
    response.close.assert_called_once()
    assert post.call_args.args == ("https://proxy.example/custom/chat/completions",)
    kwargs = post.call_args.kwargs
    assert kwargs["headers"]["Authorization"] == f"Bearer {SECRET}"
    assert kwargs["headers"]["X-Trace"] == "trace"
    assert kwargs["headers"]["Content-Type"] == "application/json"
    assert kwargs["stream"] is stream
    assert STRICT_ACTUAL_USAGE_KEY not in str(kwargs)
    assert SECRET not in kwargs["data"].decode()
    assert STRICT_ACTUAL_USAGE_KEY not in caplog.text
    assert SECRET not in caplog.text
    assert extra[STRICT_ACTUAL_USAGE_KEY] == "true"
    body = json.loads(kwargs["data"])
    assert body["model"] == "alias"
    assert body["max_tokens"] == 128
    assert body["messages"] == [{"role": "user", "content": "hi"}]
    assert body["stream"] is stream
    if stream:
        assert body["stream_options"] == {"include_usage": True}
        assert chunks[-1].delta.finish_reason == "stop"
    else:
        assert "stream_options" not in body
    assert "".join(c.delta.message.content for c in chunks) == "你好"
    assert all(c.delta.usage is None for c in chunks[:-1])
    result = chunks[-1].delta.usage
    assert result.prompt_tokens == usage["prompt_tokens"]
    assert result.completion_tokens == usage["completion_tokens"]
    assert result.total_tokens == sum(usage.values())


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize(
    "usage",
    [
        ABSENT,
        None,
        {},
        [],
        True,
        "0",
        {"total_tokens": 42},
        {"prompt_tokens": 0},
        {"completion_tokens": 2},
        *[
            {**USAGE, field: bad}
            for field in USAGE
            for bad in (None, True, False, "0", -1, 0.0, {}, [])
        ],
    ],
)
def test_no_estimation_for_missing_or_invalid_counts(
    model, wire, no_estimates, stream, usage
):
    wire[0](payload(usage, stream))
    with patch.object(model, "_calc_response_usage") as calculate:
        if stream:
            chunks = list(invoke(model, stream))
            assert chunks[0].delta.message.content == "你好"
            assert chunks[-1].delta.finish_reason == "stop"
            assert chunks[-1].model_dump(mode="json")["delta"]["usage"] is None
        else:
            with pytest.raises(InvokeBadRequestError, match=MISSING_USAGE_MESSAGE):
                list(invoke(model, stream))
        calculate.assert_not_called()


@pytest.mark.parametrize(
    ("events", "total"),
    [
        ([{**CONTENT, "usage": USAGE}, FINISH], None),
        ([CONTENT, {"choices": [], "usage": USAGE}, FINISH], None),
        ([CONTENT, {**FINISH, "usage": ZERO}], 0),
        ([CONTENT, {**FINISH, "usage": USAGE}, {"choices": [], "usage": {}}], None),
        (
            [
                CONTENT,
                {**FINISH, "usage": {"prompt_tokens": 7}},
                {"choices": [], "usage": {"completion_tokens": 8}},
            ],
            None,
        ),
        ([CONTENT, FINISH, {"usage": USAGE}], 20),
        ([CONTENT, {**FINISH, "usage": ZERO}, {"choices": [], "usage": USAGE}], 20),
    ],
)
def test_only_terminal_whole_pairs_count(model, wire, no_estimates, events, total):
    wire[0](events)
    chunks = list(invoke(model, True))
    assert len(chunks) == 2
    usage = chunks[-1].delta.usage
    assert (usage.total_tokens if usage is not None else None) == total


@pytest.mark.parametrize(
    "events",
    [
        [CONTENT, {"usage": USAGE}],
        [CONTENT, FINISH, FINISH],
        [CONTENT, FINISH, {"choices": False, "usage": USAGE}],
        [
            CONTENT,
            {
                "choices": [
                    {
                        "delta": {"tool_calls": [{"id": {"echo": SECRET}}]},
                        "finish_reason": "tool_calls",
                    }
                ]
            },
        ],
        [{"choices": [{"delta": {}, "finish_reason": "error"}], "usage": USAGE}],
        "data: invalid json\n\n",
        [CONTENT, {"error": {"message": f"{SECRET} {STRICT_ACTUAL_USAGE_KEY}"}}],
    ],
)
def test_invalid_or_truncated_stream_is_not_a_completion(
    model, wire, no_estimates, events, caplog
):
    wire[0](events)
    with caplog.at_level(logging.DEBUG), pytest.raises(InvokeConnectionError) as exc:
        list(invoke(model, True))
    wire[2].close.assert_called_once()
    for private in (SECRET, STRICT_ACTUAL_USAGE_KEY):
        assert private not in str(exc.value) + caplog.text


def test_consumer_can_cancel_before_usage(model, wire, no_estimates):
    wire[0](payload(USAGE, True))
    stream = invoke(model, True)
    with patch.object(model, "_calc_response_usage") as calculate:
        assert next(stream).delta.message.content == "你好"
        stream.close()
        wire[2].close.assert_called_once()
        calculate.assert_not_called()


@pytest.mark.parametrize(
    ("status", "error"),
    [
        (400, InvokeBadRequestError),
        (401, InvokeAuthorizationError),
        (429, InvokeRateLimitError),
        (503, InvokeServerUnavailableError),
        (200, InvokeBadRequestError),
        (None, InvokeConnectionError),
    ],
)
def test_error_echo_is_private(model, wire, no_estimates, caplog, status, error):
    send, post, _ = wire
    echo = f"{SECRET} {STRICT_ACTUAL_USAGE_KEY}"
    if status is None:
        post.side_effect = requests.ConnectionError(echo)
    else:
        send({"error": {"message": echo}}, status)
    with caplog.at_level(logging.DEBUG), pytest.raises(error) as exc:
        list(invoke(model, False))
    for private in (SECRET, STRICT_ACTUAL_USAGE_KEY):
        assert private not in str(exc.value) + caplog.text


@pytest.mark.parametrize("flag", [ABSENT, False, "false", "True", None, 1])
@pytest.mark.parametrize("stream", [False, True])
def test_legacy_path_keeps_sdk_estimation(model, wire, flag, stream):
    wire[0](payload(None, stream))
    with patch.object(model, "_num_tokens_from_string", side_effect=[11, 4]) as count:
        chunks = list(invoke(model, stream, flag))
    assert count.call_count == 2
    assert chunks[-1].delta.usage.total_tokens == 15
    assert "stream_options" not in json.loads(wire[1].call_args.kwargs["data"])


def test_parameters_cannot_enable_strict_billing(model):
    with patch.object(
        OAICompatLargeLanguageModel, "_invoke", return_value="legacy"
    ) as legacy:
        assert (
            model._invoke(
                MODEL,
                {"api_key": SECRET, "endpoint_url": ""},
                [UserPromptMessage(content="hi")],
                {STRICT_ACTUAL_USAGE_KEY: True},
            )
            == "legacy"
        )
        legacy.assert_called_once()
        assert STRICT_ACTUAL_USAGE_KEY not in legacy.call_args.args[3]


@pytest.mark.parametrize("call_id", [None, 5, {"echo": SECRET}, "call-1"])
def test_blocking_tool_ids_are_strings(model, wire, no_estimates, call_id):
    body = payload(USAGE, False)
    body["choices"][0]["message"]["tool_calls"] = [
        {
            "id": call_id,
            "type": "function",
            "function": {"name": "lookup", "arguments": "{}"},
        }
    ]
    wire[0](body)
    if isinstance(call_id, str):
        final = list(invoke(model, False))[-1].delta
        assert final.message.tool_calls[0].id == call_id
    else:
        with pytest.raises(InvokeBadRequestError, match="Invalid tool call ID") as exc:
            list(invoke(model, False))
        assert SECRET not in str(exc.value)
    wire[2].close.assert_called_once()


def test_tool_fragments_are_reassembled_by_index(model, wire, no_estimates):
    def fragment(index, args, **fields):
        return {
            "index": index,
            "function": {"arguments": args, "name": fields.get("name")},
            "id": fields.get("id"),
        }

    wire[0](
        [
            {
                "choices": [
                    {
                        "delta": {
                            "tool_calls": [
                                fragment(0, '{"x":', id="a", name="one"),
                                fragment(1, '{"y":', id="b", name="two"),
                            ]
                        }
                    }
                ]
            },
            {
                "choices": [
                    {
                        "delta": {"tool_calls": [fragment(1, "2}"), fragment(0, "1}")]},
                        "finish_reason": "tool_calls",
                    }
                ],
                "usage": USAGE,
            },
        ]
    )
    chunks = list(invoke(model, True))
    final = chunks[-1].delta
    assert final.finish_reason == "tool_calls"
    assert final.usage.total_tokens == 20
    assert [
        (t.id, t.function.name, t.function.arguments) for t in final.message.tool_calls
    ] == [("a", "one", '{"x":1}'), ("b", "two", '{"y":2}')]


@pytest.mark.parametrize(
    ("file", "name"),
    [("grok-4-3", "grok-4.3"), ("grok-4.5", "grok-4.5"), ("grok-4.6", "grok-4.6")],
)
def test_paid_grok_models_declare_and_forward_output_cap(file, name, wire):
    schema = yaml.safe_load((ROOT / f"{file}.yaml").read_text())
    assert schema["model"] == name
    (rule,) = [r for r in schema["parameter_rules"] if r["name"] == "max_tokens"]
    assert rule["use_template"] == "max_tokens"
    assert type(rule["max"]) is int and rule["max"] == 128000
    assert rule["min"] == 1
    provider = XAILargeLanguageModel([AIModelEntity.model_validate(schema)])
    wire[0](payload(USAGE, False))
    creds = {"api_key": SECRET, STRICT_ACTUAL_USAGE_KEY: True}
    messages = [UserPromptMessage(content="hi")]
    list(
        provider.invoke(
            name, creds, messages, {"max_tokens": rule["max"]}, stream=False
        )
    )
    assert json.loads(wire[1].call_args.kwargs["data"])["max_tokens"] == rule["max"]
    with pytest.raises(ValueError, match="max_tokens"):
        list(
            provider.invoke(
                name, creds, messages, {"max_tokens": rule["max"] + 1}, stream=False
            )
        )
    wire[1].assert_called_once()


def test_null_endpoint_uses_default_in_strict_mode(model, wire, no_estimates):
    wire[0](payload(USAGE, False))
    list(invoke(model, False, credentials={"endpoint_url": None}))
    assert wire[1].call_args.args == ("https://api.x.ai/v1/chat/completions",)


def test_grok_request_and_reasoning(model, wire, no_estimates):
    wire[0](
        [
            {"choices": [{"delta": {"reasoning_content": "reason"}}]},
            CONTENT,
            {**FINISH, "usage": USAGE},
        ]
    )
    schema = {"name": "reply", "schema": {"type": "object"}}
    chunks = list(
        invoke(
            model,
            True,
            reasoning_effort="high",
            service_tier="priority",
            response_format="json_schema",
            json_schema=json.dumps(schema),
            search_parameters='{"mode":"auto"}',
            tools=[PromptMessageTool(name="lookup", description="read", parameters={})],
        )
    )
    assert wire[1].call_args.args == ("https://api.x.ai/v1/chat/completions",)
    body = json.loads(wire[1].call_args.kwargs["data"])
    assert body["service_tier"] == "priority" and body["reasoning_effort"] == "high"
    assert body["response_format"] == {"type": "json_schema", "json_schema": schema}
    assert body["search_parameters"] == {"mode": "auto"}
    assert (
        body["tool_choice"] == "auto"
        and body["tools"][0]["function"]["name"] == "lookup"
    )
    assert "stop" not in body
    assert (
        "".join(c.delta.message.content for c in chunks)
        == "<think>\nreason\n</think>你好"
    )
