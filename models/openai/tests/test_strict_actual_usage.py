"""Exercise the hosted usage contract through the real SDK and mocked HTTP.

Use wire JSON rather than only mocked SDK objects: the OpenAI SDK may
coerce malformed usage values (e.g. true or "0") to integers on parsing.
"""

import json
import logging
from decimal import Decimal
from pathlib import Path

import httpx2
import pytest
import yaml
from dify_plugin.core.entities.plugin.request import ModelInvokeLLMRequest
from dify_plugin.entities.model import AIModelEntity
from dify_plugin.entities.model.message import UserPromptMessage
from dify_plugin.errors.model import InvokeBadRequestError
from openai import OpenAI

from models.llm import llm, responses, tokens
from models.llm._strict_usage import STRICT_ACTUAL_USAGE_KEY

MODEL = "gpt-4o-mini"
ROOT = Path(__file__).resolve().parents[1]
ABSENT = object()


@pytest.fixture
def model():
    return load_model(MODEL)


def load_model(name):
    schema = yaml.safe_load((ROOT / "models/llm" / f"{name}.yaml").read_text())
    return llm.OpenAILargeLanguageModel([AIModelEntity.model_validate(schema)])


@pytest.fixture
def wire(monkeypatch):
    requests = []
    clients = []
    constructor_kwargs = []
    reply = {}

    def handler(request):
        requests.append(request)
        if "events" in reply:
            return httpx2.Response(
                200,
                headers={"content-type": "text/event-stream"},
                content="".join(
                    f"data: {json.dumps(event)}\n\n" for event in reply["events"]
                )
                + "data: [DONE]\n\n",
            )
        return httpx2.Response(200, json=reply["body"])

    def factory(**kwargs):
        constructor_kwargs.append(kwargs)
        client = OpenAI(
            **kwargs,
            http_client=httpx2.Client(transport=httpx2.MockTransport(handler)),
            max_retries=0,
        )
        clients.append(client)
        return client

    monkeypatch.setattr(llm, "OpenAI", factory)
    yield reply, requests, constructor_kwargs
    for client in clients:
        client.close()


def usage(protocol, counts=(13, 7)):
    if protocol == "responses":
        return {
            "input_tokens": counts[0],
            "output_tokens": counts[1],
            "total_tokens": sum(counts),
            "input_tokens_details": {"cached_tokens": 0},
            "output_tokens_details": {"reasoning_tokens": 0},
        }
    return {
        "prompt_tokens": counts[0],
        "completion_tokens": counts[1],
        "total_tokens": sum(counts),
    }


def set_reply(
    reply, protocol, stream, reported_usage, *, usage_on_finish=False, model_name=MODEL
):
    body = {"id": "test_response", "model": model_name}
    usage_fields = {} if reported_usage is ABSENT else {"usage": reported_usage}
    if protocol == "responses":
        terminal = {
            **body,
            **usage_fields,
            "object": "response",
            "created_at": 1,
            "status": "completed",
            "output": [
                {
                    "id": "msg_1",
                    "type": "message",
                    "role": "assistant",
                    "status": "completed",
                    "content": [
                        {
                            "type": "output_text",
                            "text": "hello world",
                            "annotations": [],
                        }
                    ],
                }
            ],
        }
        if stream:
            reply["events"] = [
                {"type": "response.output_text.delta", "delta": "hello "},
                {"type": "response.output_text.delta", "delta": "world"},
                {"type": "response.completed", "response": terminal},
            ]
        else:
            reply["body"] = terminal
    elif stream:
        base = {**body, "object": "chat.completion.chunk", "created": 1}
        reply["events"] = [
            {
                **base,
                "choices": [
                    {
                        "index": 0,
                        "delta": {"content": text},
                        "finish_reason": None,
                    }
                ],
                "usage": None,
            }
            for text in ("hello ", "world")
        ]
        reply["events"].append(
            {
                **base,
                "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                **(usage_fields if usage_on_finish else {}),
            }
        )
        if not usage_on_finish and reported_usage is not ABSENT:
            reply["events"].append({**base, "choices": [], **usage_fields})
    else:
        reply["body"] = {
            **body,
            **usage_fields,
            "object": "chat.completion",
            "created": 1,
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": "hello world"},
                    "finish_reason": "stop",
                    "logprobs": None,
                }
            ],
        }


def invoke(model, protocol, stream, flag=True, *, model_name=MODEL, **params):
    credentials = {
        "openai_api_key": "test-key",
        "openai_api_base": "https://proxy.example/v1",
    }
    if protocol == "chat":
        credentials["api_protocol"] = "chat"
    if flag is not ABSENT:
        credentials[STRICT_ACTUAL_USAGE_KEY] = flag
    return model.invoke(
        model_name,
        credentials,
        [UserPromptMessage(content="hello")],
        model_parameters={"max_tokens": 20, **params},
        stream=stream,
    )


def assert_text(chunks, stream):
    assert "".join(chunk.delta.message.get_text_content() for chunk in chunks) == (
        "hello world"
    )
    if stream:
        assert [chunk.delta.message.content for chunk in chunks] == [
            "hello ",
            "world",
            "",
        ]
        assert all(chunk.delta.usage is None for chunk in chunks[:-1])
        assert chunks[-1].delta.finish_reason == "stop"
    else:
        assert len(chunks) == 1


@pytest.fixture
def no_estimates(mocker):
    return [
        mocker.patch.object(
            tokens, name, side_effect=AssertionError("Unexpected local estimation")
        )
        for name in ("count_messages", "count_text")
    ]


@pytest.mark.parametrize("protocol", ["responses", "chat"])
@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("counts", [(13, 7), (0, 0)])
@pytest.mark.parametrize("flag", [True, "true"])
def test_strict_actual_usage_is_preserved(
    protocol, stream, counts, flag, model, wire, no_estimates, caplog
):
    reply, requests, constructor_kwargs = wire
    set_reply(reply, protocol, stream, usage(protocol, counts))
    with caplog.at_level(logging.DEBUG):
        chunks = list(invoke(model, protocol, stream, flag))

    assert_text(chunks, stream)
    reported = chunks[-1].delta.usage
    assert (reported.prompt_tokens, reported.completion_tokens) == counts
    assert reported.total_tokens == sum(counts)
    assert all(mock.call_count == 0 for mock in no_estimates)
    assert len(requests) == 1
    request = requests[0]
    assert constructor_kwargs == [
        {"api_key": "test-key", "base_url": "https://proxy.example/v1"}
    ]
    assert request.url.path == (
        "/v1/responses" if protocol == "responses" else "/v1/chat/completions"
    )
    assert STRICT_ACTUAL_USAGE_KEY not in request.content.decode()
    assert STRICT_ACTUAL_USAGE_KEY not in str(request.headers)
    assert STRICT_ACTUAL_USAGE_KEY not in caplog.text
    body = json.loads(request.content)
    assert body["max_output_tokens" if protocol == "responses" else "max_tokens"] == 20
    if protocol == "chat" and stream:
        assert body["stream_options"] == {"include_usage": True}


@pytest.mark.parametrize("protocol", ["responses", "chat"])
@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize(
    "malformed",
    [
        "absent",
        "null",
        "empty",
        "missing_input",
        "missing_output",
        "null_input",
        "null_output",
        "negative_input",
        "negative_output",
        "bool_input",
        "bool_output",
        "float_input",
        "float_output",
        "string_input",
        "string_output",
    ],
)
def test_strict_missing_or_invalid_usage_never_estimates(
    protocol, stream, malformed, model, wire, no_estimates, mocker
):
    reply, _, _ = wire
    input_field, output_field = (
        ("input_tokens", "output_tokens")
        if protocol == "responses"
        else ("prompt_tokens", "completion_tokens")
    )
    reported = usage(protocol)
    if malformed == "absent":
        reported = ABSENT
    elif malformed == "null":
        reported = None
    elif malformed == "empty":
        reported = {}
    else:
        kind, direction = malformed.split("_")
        name = input_field if direction == "input" else output_field
        if kind == "missing":
            del reported[name]
        else:
            reported[name] = {
                "null": None,
                "negative": -1,
                "bool": direction == "input",
                "float": 0.0,
                "string": "0",
            }[kind]
    set_reply(reply, protocol, stream, reported)
    calculate = mocker.spy(model, "_calc_response_usage")

    result = invoke(model, protocol, stream)
    if stream:
        first = next(result)
        assert first.delta.message.content == "hello "
        chunks = [first, *result]
        assert_text(chunks, stream)
        assert chunks[-1].delta.usage is None
        assert chunks[-1].model_dump(mode="json")["delta"]["usage"] is None
    else:
        with pytest.raises(
            InvokeBadRequestError, match="Upstream response missing billable usage"
        ):
            list(result)
    assert all(mock.call_count == 0 for mock in no_estimates)
    calculate.assert_not_called()


@pytest.mark.parametrize("case", ["early_only", "finish", "invalid_after_finish"])
def test_strict_chat_stream_requires_final_usage(case, model, wire, no_estimates):
    reply, _, _ = wire
    set_reply(
        reply,
        "chat",
        True,
        ABSENT if case == "early_only" else usage("chat", (0, 0)),
        usage_on_finish=True,
    )
    if case == "early_only":
        reply["events"][0]["usage"] = usage("chat")
    elif case == "invalid_after_finish":
        reply["events"].append({"model": MODEL, "choices": [], "usage": {}})
    chunks = list(invoke(model, "chat", True))
    assert_text(chunks, True)
    if case == "finish":
        assert chunks[-1].delta.usage.total_tokens == 0
    else:
        assert chunks[-1].delta.usage is None
    assert all(mock.call_count == 0 for mock in no_estimates)


@pytest.mark.parametrize("protocol", ["responses", "chat"])
@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("flag", [ABSENT, False, "false", None, 1, "True"])
def test_non_strict_mode_still_estimates(protocol, stream, flag, model, wire, mocker):
    reply, _, _ = wire
    set_reply(reply, protocol, stream, None)
    count_messages = mocker.patch.object(tokens, "count_messages", return_value=11)
    count_text = mocker.patch.object(tokens, "count_text", return_value=4)
    chunks = list(invoke(model, protocol, stream, flag))
    assert_text(chunks, stream)
    reported = chunks[-1].delta.usage
    assert reported.prompt_tokens == 11
    if protocol == "chat" and not stream:
        assert reported.completion_tokens == 11
        assert count_messages.call_count == 2
        count_text.assert_not_called()
    else:
        assert reported.completion_tokens == 4
        count_messages.assert_called_once()
        count_text.assert_called_once()


@pytest.mark.parametrize("missing_field", ["input_tokens", "output_tokens"])
def test_non_strict_responses_keeps_legacy_missing_field_default(
    missing_field, llm, prompt_messages, no_estimates
):
    # A compatible raw dict with an absent key historically defaults to 0.
    # Typed OpenAI objects may instead populate an explicit None.
    reported = usage("responses")
    del reported[missing_field]
    responses.usage(
        llm, MODEL, {}, prompt_messages, None, {"usage": reported}, "hello world", []
    )
    llm._calc_response_usage.assert_called_once_with(
        MODEL, {}, reported.get("input_tokens", 0), reported.get("output_tokens", 0)
    )
    assert all(mock.call_count == 0 for mock in no_estimates)


def test_internal_credential_survives_sdk_request_validation():
    request = ModelInvokeLLMRequest.model_validate(
        {
            "user_id": "test-user",
            "provider": "openai",
            "model_type": "llm",
            "model": MODEL,
            "credentials": {STRICT_ACTUAL_USAGE_KEY: True},
            "prompt_messages": [{"role": "user", "content": "hello"}],
            "model_parameters": {},
            "stop": None,
            "tools": None,
        }
    )
    assert request.credentials == {STRICT_ACTUAL_USAGE_KEY: True}


@pytest.mark.parametrize("protocol", ["responses", "chat"])
@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize(
    ("returned_tier", "expected_price"),
    [(None, "0.01792"), ("default", "0.00896")],
)
@pytest.mark.parametrize(
    ("model_name", "requested_tier"),
    [("gpt-6.2-astra", "priority"), ("gpt-6.3-astra", "fast")],
)
def test_strict_gpt6_pricing_keeps_cache_tokens_and_service_tier(
    protocol,
    stream,
    returned_tier,
    expected_price,
    model_name,
    requested_tier,
    wire,
    no_estimates,
):
    reply, requests, _ = wire
    reported = usage(protocol, (1000, 100))
    details = (
        "input_tokens_details" if protocol == "responses" else "prompt_tokens_details"
    )
    reported[details] = {"cached_tokens": 400}
    set_reply(reply, protocol, stream, reported, model_name=model_name)
    if stream:
        terminal = reply["events"][-1]
        if protocol == "responses":
            terminal = terminal["response"]
    else:
        terminal = reply["body"]
    if returned_tier:
        terminal["service_tier"] = returned_tier

    chunks = list(
        invoke(
            load_model(model_name),
            protocol,
            stream,
            model_name=model_name,
            service_tier=requested_tier,
        )
    )
    assert_text(chunks, stream)
    assert json.loads(requests[0].content)["service_tier"] == requested_tier
    result = chunks[-1].delta.usage
    assert (result.prompt_tokens, result.completion_tokens) == (1000, 100)
    assert result.total_price == Decimal(expected_price)


def test_strict_gpt62_chat_stream_missing_usage_skips_pricing(wire, no_estimates):
    model_name = "gpt-6.2-astra"
    reply, _, _ = wire
    set_reply(reply, "chat", True, ABSENT, model_name=model_name)
    chunks = list(invoke(load_model(model_name), "chat", True, model_name=model_name))
    assert_text(chunks, True)
    assert chunks[-1].delta.usage is None
