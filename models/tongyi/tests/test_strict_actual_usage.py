"""Exercise DashScope's actual HTTP and SSE parsing, including its zero defaults."""

import json
import logging
from pathlib import Path
from unittest.mock import Mock

import pytest
from dify_plugin.config.config import DifyPluginEnv
from dify_plugin.core.plugin_registration import PluginRegistration
from dify_plugin.entities.model import ModelType
from dify_plugin.entities.model.message import UserPromptMessage
from dify_plugin.errors.model import InvokeBadRequestError, InvokeError
from requests import Response

from models.llm._strict_usage import STRICT_ACTUAL_USAGE_KEY

ABSENT = object()
TEXT = "qwen-plus"
VISION = "qwen3-vl-plus"
KEY = "offline-token-for-strict-tests"
VALID = {"input_tokens": 13, "output_tokens": 7}
TOOL = {
    "id": "call1",
    "type": "function",
    "function": {"name": "weather", "arguments": "{}"},
}


@pytest.fixture(scope="module")
def model():
    with pytest.MonkeyPatch.context() as patch:
        patch.chdir(Path(__file__).resolve().parents[1])
        registration = PluginRegistration(DifyPluginEnv())
    return registration.get_model_instance("tongyi", ModelType.LLM)


@pytest.fixture
def wire(monkeypatch, model, caplog):
    frames = []
    requests = []

    def post(session, url, **kwargs):
        requests.append((url, kwargs))
        response = Response()
        response.status_code = 200
        response.encoding = "utf-8"
        response._content_consumed = True
        if kwargs["stream"]:
            response.headers["content-type"] = "text/event-stream"
            data = "".join(f"data: {json.dumps(frame)}\n\n" for frame in frames)
        else:
            assert len(frames) == 1
            response.headers["content-type"] = "application/json"
            data = json.dumps(frames[0])
        response._content = data.encode()
        return response

    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr("requests.Session.post", post)
    for method in ("get_num_tokens", "_get_num_tokens_by_gpt2"):
        monkeypatch.setattr(
            model, method, Mock(side_effect=AssertionError("estimated usage"))
        )
    yield frames, requests
    assert len(requests) == 1
    assert STRICT_ACTUAL_USAGE_KEY not in str(requests)
    assert STRICT_ACTUAL_USAGE_KEY not in caplog.text
    assert KEY not in caplog.text


def frame(name, text, usage=ABSENT, finish="stop", **extra):
    content = ([{"text": text}] if text else []) if name == VISION else text
    message = {"role": "assistant", "content": content, **extra}
    choice = {"message": message, "finish_reason": finish}
    body = {"request_id": "offline", "output": {"choices": [choice]}}
    if usage is not ABSENT:
        body["usage"] = usage
    return body


def invoke(model, name, stream, flag=True, **params):
    credentials = {"dashscope_api_key": KEY}
    if flag is not ABSENT:
        credentials[STRICT_ACTUAL_USAGE_KEY] = flag
    return model.invoke(
        name,
        credentials,
        [UserPromptMessage(content="hello")],
        {"max_tokens": 20, **params},
        stream=stream,
    )


def set_reply(wire, name, stream, usage):
    frames, _ = wire
    if stream:
        frames.append(
            frame(name, "hello ", {"input_tokens": 13, "output_tokens": 1}, "null")
        )
    frames.append(frame(name, "world" if stream else "hello world", usage))


def check_chunks(chunks, stream, counts):
    assert "".join(c.delta.message.get_text_content() for c in chunks) == "hello world"
    if stream:
        assert [c.delta.message.content for c in chunks] == ["hello ", "world"]
        assert chunks[-1].delta.finish_reason == "stop"
        assert chunks[0].delta.usage is None
    usage = chunks[-1].delta.usage
    if counts is None:
        assert usage is None
        assert chunks[-1].model_dump(mode="json")["delta"]["usage"] is None
    else:
        assert (usage.prompt_tokens, usage.completion_tokens) == counts
        assert usage.total_tokens == sum(counts)


@pytest.mark.parametrize("name", [TEXT, "qwen-max", VISION])
@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("flag", [True, "true"])
@pytest.mark.parametrize("counts", [(13, 7), (0, 0), (0, 7), (13, 0)])
def test_wire_counts(model, wire, name, stream, flag, counts):
    set_reply(
        wire, name, stream, {"input_tokens": counts[0], "output_tokens": counts[1]}
    )
    check_chunks(list(invoke(model, name, stream, flag)), stream, counts)
    url, request = wire[1][0]
    assert ("multimodal-generation" if name == VISION else "text-generation") in url
    assert request["stream"] == stream
    assert json.loads(request["data"])["parameters"]["max_tokens"] == 20


INVALID = [ABSENT, None, {}, "bad", [], {"input_tokens": 13}, {"output_tokens": 7}] + [
    {**VALID, field: value}
    for field in VALID
    for value in (None, False, True, 0.0, 1.5, "0", "bad", -1)
]


@pytest.mark.parametrize("name", [TEXT, VISION])
@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("usage", INVALID)
def test_invalid_never_billed(model, wire, monkeypatch, name, stream, usage):
    set_reply(wire, name, stream, usage)
    calculate = Mock(side_effect=AssertionError("priced invalid usage"))
    monkeypatch.setattr(model, "_calc_response_usage", calculate)
    result = invoke(model, name, stream)
    if stream:
        check_chunks(list(result), True, None)
    else:
        with pytest.raises(
            InvokeBadRequestError, match="Upstream response missing billable usage"
        ):
            list(result)
    calculate.assert_not_called()


@pytest.mark.parametrize("name", [TEXT, VISION])
@pytest.mark.parametrize("flag", [ABSENT, False, "false", None, 1, "True", " true"])
@pytest.mark.parametrize("stream", [False, True])
def test_legacy_sdk_zero_default(model, wire, name, flag, stream):
    set_reply(wire, name, stream, {"input_tokens": 13})
    check_chunks(list(invoke(model, name, stream, flag)), stream, (13, 0))


@pytest.mark.parametrize("name", [TEXT, VISION])
@pytest.mark.parametrize("tail,expected", [(VALID, (13, 7)), ({}, None)])
def test_usage_only_after_finish(model, wire, name, tail, expected):
    set_reply(wire, name, True, {"input_tokens": 10, "output_tokens": 5})
    wire[0].append({"usage": tail})
    check_chunks(list(invoke(model, name, True)), True, expected)


@pytest.mark.parametrize("name", ["qwen-plus-latest", VISION])
@pytest.mark.parametrize("usage", [VALID, ABSENT])
def test_forced_thinking_stream(model, wire, name, usage):
    wire[0].extend(
        [
            frame(name, "", VALID, "null", reasoning_content="thinking"),
            frame(name, "answer", usage),
        ]
    )
    chunks = list(invoke(model, name, False, enable_thinking=True))
    assert wire[1][0][1]["stream"] is True
    assert (
        "".join(c.delta.message.content for c in chunks)
        == "<think>\nthinking\n</think>answer"
    )
    assert chunks[0].delta.usage is None
    if usage is ABSENT:
        assert chunks[-1].delta.usage is None
    else:
        assert chunks[-1].delta.usage.total_tokens == 20


@pytest.mark.parametrize("name", [TEXT, VISION])
@pytest.mark.parametrize("usage", [VALID, ABSENT])
def test_tool_call_terminal(model, wire, name, usage):
    wire[0].extend(
        [
            frame(name, "", VALID, "null", tool_calls=[TOOL]),
            frame(name, "", usage, "tool_calls"),
            {"output": {"choices": []}, "usage": usage}
            if usage is not ABSENT
            else {"output": {}},
        ]
    )
    (chunk,) = list(invoke(model, name, True))
    assert chunk.delta.finish_reason == "tool_calls"
    assert [call.model_dump() for call in chunk.delta.message.tool_calls] == [TOOL]
    if usage is ABSENT:
        assert chunk.delta.usage is None
    else:
        assert chunk.delta.usage.total_tokens == 20


def test_no_finish_never_bills(model, wire):
    wire[0].extend([frame(TEXT, "partial", VALID, "null"), {"usage": VALID}])
    (chunk,) = list(invoke(model, TEXT, True))
    assert chunk.delta.message.content == "partial"
    assert chunk.delta.usage is None


def test_unfinished_tool_call_still_fails(model, wire):
    wire[0].append(frame(TEXT, "", VALID, "null", tool_calls=[TOOL]))
    with pytest.raises(InvokeError, match="without a successful finish reason"):
        list(invoke(model, TEXT, True))


def test_flag_is_reserved_in_parameters_and_custom_headers(model, wire):
    wire[0].append(frame(TEXT, "answer", VALID))
    model._generate(
        TEXT,
        {"dashscope_api_key": KEY, STRICT_ACTUAL_USAGE_KEY: True},
        [UserPromptMessage(content="hello")],
        {
            STRICT_ACTUAL_USAGE_KEY: True,
            "extra_headers": json.dumps(
                {STRICT_ACTUAL_USAGE_KEY: "true", "X-Test": "keep"}
            ),
        },
        stream=False,
    )
    assert wire[1][0][1]["headers"]["X-Test"] == "keep"
