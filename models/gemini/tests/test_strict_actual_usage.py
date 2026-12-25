"""Exercise the real GenAI SDK against offline HTTP and SSE fixtures."""

import json
import logging
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from unittest.mock import Mock

import httpx
import pytest
import yaml
from dify_plugin.entities.model import AIModelEntity
from dify_plugin.entities.model.message import UserPromptMessage
from dify_plugin.errors.model import InvokeBadRequestError
from google import genai

from models.llm._strict_usage import STRICT_ACTUAL_USAGE_KEY
from models.llm.llm import GoogleLargeLanguageModel

ABSENT = object()
KEY = "offline-strict-usage-key"
GENERATE = "generate"
INTERACTIONS = "interactions"
MODEL = "gemini-3.5-flash"
SCHEMAS = Path(__file__).parents[1] / "models/llm"
REQUIRED = {
    GENERATE: ("promptTokenCount", "candidatesTokenCount"),
    INTERACTIONS: ("total_input_tokens", "total_output_tokens"),
}
OPTIONAL = {
    GENERATE: ("thoughtsTokenCount", "toolUsePromptTokenCount"),
    INTERACTIONS: ("total_thought_tokens",),
}


@pytest.fixture(scope="module")
def model():
    return GoogleLargeLanguageModel(
        [
            AIModelEntity.model_validate(
                yaml.safe_load((SCHEMAS / f"{name}.yaml").read_text())
            )
            for name in (
                MODEL,
                "gemini-2.5-flash",
                "gemini-3.7-flash",
                "gemini-flash-latest",
            )
        ]
    )


@pytest.fixture
def wire(monkeypatch, caplog):
    replies = []
    requests = []
    factory = genai.Client

    def handler(request):
        requests.append(request)
        body = replies.pop(0)
        if isinstance(body, list):
            return httpx.Response(
                200,
                headers={"Content-Type": "text/event-stream"},
                content="".join(f"data: {json.dumps(event)}\n\n" for event in body),
            )
        return httpx.Response(200, json=body)

    def client(**kwargs):
        assert set(kwargs) == {"api_key", "http_options"}
        kwargs["http_options"].httpx_client = http
        return factory(**kwargs)

    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(genai, "Client", client)
    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        yield replies, requests
    assert not replies
    assert requests
    for request in requests:
        assert STRICT_ACTUAL_USAGE_KEY not in str(request.url)
        assert STRICT_ACTUAL_USAGE_KEY not in str(request.headers)
        assert STRICT_ACTUAL_USAGE_KEY not in request.content.decode()
    assert STRICT_ACTUAL_USAGE_KEY not in caplog.text
    assert KEY not in caplog.text


@pytest.fixture
def no_estimates(model, monkeypatch):
    for name in ("get_num_tokens", "_get_num_tokens_by_gpt2"):
        monkeypatch.setattr(
            model, name, Mock(side_effect=AssertionError("estimated usage"))
        )


def report(protocol, prompt=13, completion=7):
    p, c = REQUIRED[protocol]
    return {p: prompt, c: completion}


def candidate(text, finish=False):
    choice = {"content": {"role": "model", "parts": [{"text": text}]}}
    if finish:
        choice["finishReason"] = "STOP"
    return {"candidates": [choice]}


def set_reply(wire, protocol, stream, usage):
    if protocol == INTERACTIONS:
        interaction = {"id": "offline", "status": "completed"}
        if usage is not ABSENT:
            interaction["usage"] = usage
        if stream:
            body = [
                {
                    "event_type": "step.delta",
                    "index": 0,
                    "delta": {"type": "text", "text": "answer"},
                },
                {"event_type": "interaction.completed", "interaction": interaction},
            ]
        else:
            body = {
                **interaction,
                "steps": [
                    {
                        "type": "model_output",
                        "content": [{"type": "text", "text": "answer"}],
                    }
                ],
            }
    else:
        last = candidate("wer" if stream else "answer", finish=True)
        if usage is not ABSENT:
            last["usageMetadata"] = usage
        body = [candidate("ans"), last] if stream else last
    wire[0].append(body)
    return body


def invoke(model, protocol, stream, flag=True, name=MODEL, **kwargs):
    credentials = {"google_api_key": KEY, "google_base_url": "https://offline.example"}
    if flag is not ABSENT:
        credentials[STRICT_ACTUAL_USAGE_KEY] = flag
    params = {"max_output_tokens": 64, **kwargs}
    if protocol == INTERACTIONS:
        params.update(json_schema='{"type":"object"}', grounding=True)
    return model.invoke(
        name,
        credentials,
        [UserPromptMessage(content="question")],
        params,
        stream=stream,
    )


def check_chunks(chunks, stream, counts):
    assert "".join(c.delta.message.get_text_content() for c in chunks) == "answer"
    if stream:
        assert all(c.delta.usage is None for c in chunks[:-1])
        assert len([c for c in chunks if c.delta.finish_reason]) == 1
        assert chunks[-1].delta.finish_reason.lower() == "stop"
    else:
        assert len(chunks) == 1
    usage = chunks[-1].delta.usage
    if counts is None:
        assert usage is None
        assert chunks[-1].model_dump(mode="json")["delta"]["usage"] is None
    else:
        assert (usage.prompt_tokens, usage.completion_tokens) == counts
        assert usage.total_tokens == sum(counts)


@pytest.mark.parametrize("protocol", [GENERATE, INTERACTIONS])
@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("flag", [True, "true"])
@pytest.mark.parametrize("counts", [(13, 7), (0, 0), (0, 7), (13, 0)])
def test_counts(model, wire, no_estimates, protocol, stream, flag, counts):
    set_reply(wire, protocol, stream, report(protocol, *counts))
    check_chunks(list(invoke(model, protocol, stream, flag)), stream, counts)
    (request,) = wire[1]
    body = json.loads(request.content)
    if protocol == INTERACTIONS:
        assert request.url.path.endswith("/interactions")
        assert body["generation_config"]["max_output_tokens"] == 64
        assert body["tools"][0]["type"] == "google_search"
        assert body["response_format"]["mime_type"] == "application/json"
    else:
        assert request.url.path.endswith(
            ":streamGenerateContent" if stream else ":generateContent"
        )
        assert body["generationConfig"]["maxOutputTokens"] == 64


def invalid_reports():
    for protocol in (GENERATE, INTERACTIONS):
        for bad in [ABSENT, None, {}, [], "bad"]:
            yield protocol, bad
        for field in REQUIRED[protocol]:
            usage = report(protocol)
            del usage[field]
            yield protocol, usage
        for field in REQUIRED[protocol] + OPTIONAL[protocol]:
            for bad in (None, False, True, 0.0, 1.5, "0", "bad", -1):
                yield protocol, {**report(protocol), field: bad}


@pytest.mark.parametrize("protocol,usage", invalid_reports())
@pytest.mark.parametrize("stream", [False, True])
def test_missing_or_malformed(
    model, wire, no_estimates, monkeypatch, protocol, stream, usage
):
    set_reply(wire, protocol, stream, usage)
    calc = Mock(side_effect=AssertionError("priced invalid usage"))
    monkeypatch.setattr(model, "_calc_response_usage", calc)
    result = invoke(model, protocol, stream)
    if stream:
        check_chunks(list(result), True, None)
    else:
        with pytest.raises(
            InvokeBadRequestError, match="Upstream response missing billable usage"
        ):
            list(result)
    calc.assert_not_called()


@pytest.mark.parametrize(
    "protocol,name",
    [(GENERATE, "gemini-2.5-flash")]
    + [
        (protocol, name)
        for protocol in (GENERATE, INTERACTIONS)
        for name in (MODEL, "gemini-3.7-flash")
    ],
)
@pytest.mark.parametrize("stream", [False, True])
def test_thought_and_tool_counts(model, wire, no_estimates, name, stream, protocol):
    usage = report(protocol)
    usage[OPTIONAL[protocol][0]] = 3
    if protocol == GENERATE:
        usage.update(toolUsePromptTokenCount=4, cachedContentTokenCount=2)
    set_reply(wire, protocol, stream, usage)
    chunks = list(invoke(model, protocol, stream, name=name))
    check_chunks(chunks, stream, (17 if protocol == GENERATE else 13, 10))


@pytest.mark.parametrize("empty_candidates", [True, False])
@pytest.mark.parametrize(
    "tail,counts",
    [
        (report(GENERATE, 0, 0), (0, 0)),
        (
            {**report(GENERATE), "thoughtsTokenCount": 3, "toolUsePromptTokenCount": 4},
            (17, 10),
        ),
        ({}, None),
        ({"promptTokenCount": 13, "candidatesTokenCount": "7"}, None),
    ],
)
def test_metadata_only_tail(model, wire, no_estimates, empty_candidates, tail, counts):
    events = set_reply(wire, GENERATE, True, ABSENT if counts else report(GENERATE))
    events.append({"usageMetadata": tail})
    if empty_candidates:
        events[-1]["candidates"] = []
    chunks = list(invoke(model, GENERATE, True, grounding=True))
    check_chunks(chunks, True, counts)
    if counts == (17, 10):
        # Search tokens remain in physical usage and outside token pricing.
        usage = chunks[-1].delta.usage
        billable = Decimal(13) * usage.prompt_unit_price * usage.prompt_price_unit
        assert usage.prompt_price == billable.quantize(
            Decimal("0.0000001"), rounding=ROUND_HALF_UP
        )


@pytest.mark.parametrize("version_in_tail", [False, True])
def test_flash_alias_stream_prices_separate_version_and_usage(
    model, wire, no_estimates, version_in_tail
):
    events = set_reply(wire, GENERATE, True, ABSENT)
    events.append({"usageMetadata": report(GENERATE, 100, 10)})
    version = {"modelVersion": f"models/{MODEL}"}
    if version_in_tail:
        events[-1].update(version)
    else:
        events.insert(0, version)

    chunks = list(invoke(model, GENERATE, True, name="gemini-flash-latest"))
    check_chunks(chunks, True, (100, 10))
    price = model.get_model_schema(MODEL).pricing
    assert (
        chunks[-1].delta.usage.total_price
        == (100 * price.input + 10 * price.output) * price.unit
    )


def test_no_early_or_modality_fallback(model, wire, no_estimates):
    events = set_reply(
        wire,
        GENERATE,
        True,
        {
            "promptTokensDetails": [{"modality": "TEXT", "tokenCount": 13}],
            "candidatesTokenCount": 7,
        },
    )
    events[0]["usageMetadata"] = report(GENERATE)
    events.insert(0, {"usageMetadata": report(GENERATE)})
    check_chunks(list(invoke(model, GENERATE, True)), True, None)


def test_repeated_finish_preserves_all_content(model, wire, no_estimates):
    events = set_reply(wire, GENERATE, True, report(GENERATE))
    events[0]["candidates"][0]["finishReason"] = "STOP"
    events[0]["usageMetadata"] = report(GENERATE, 1, 1)
    check_chunks(list(invoke(model, GENERATE, True)), True, (13, 7))


def test_early_snapshot_cannot_settle(model, wire, no_estimates):
    events = set_reply(wire, GENERATE, True, ABSENT)
    events[0]["usageMetadata"] = report(GENERATE)
    check_chunks(list(invoke(model, GENERATE, True)), True, None)


def test_empty_candidates_missing_usage(model, wire, no_estimates):
    wire[0].append({"candidates": []})
    with pytest.raises(
        InvokeBadRequestError, match="Upstream response missing billable usage"
    ):
        list(invoke(model, GENERATE, False))


def test_legacy_generate_ignores_metadata_tail(model, wire, monkeypatch):
    monkeypatch.setattr(model, "get_num_tokens", Mock(side_effect=[9, 3]))
    events = set_reply(wire, GENERATE, True, ABSENT)
    events.append({"usageMetadata": report(GENERATE)})
    check_chunks(list(invoke(model, GENERATE, True, ABSENT)), True, (9, 3))


def test_prompt_zero_overrides_details(model, wire, no_estimates):
    set_reply(
        wire,
        GENERATE,
        False,
        {
            **report(GENERATE, 0, 0),
            "promptTokensDetails": [{"modality": "TEXT", "tokenCount": 13}],
        },
    )
    check_chunks(list(invoke(model, GENERATE, False)), False, (0, 0))


@pytest.mark.parametrize("flag", [ABSENT, False, None, 1, "True", "false", " true"])
@pytest.mark.parametrize("protocol", [GENERATE, INTERACTIONS])
@pytest.mark.parametrize("stream", [False, True])
def test_legacy_fallback(model, wire, monkeypatch, flag, protocol, stream):
    estimate = Mock(side_effect=[9, 3])
    monkeypatch.setattr(model, "get_num_tokens", estimate)
    set_reply(wire, protocol, stream, ABSENT)
    chunks = list(invoke(model, protocol, stream, flag))
    if stream and protocol == INTERACTIONS:
        check_chunks(chunks, True, (0, 0))
        estimate.assert_not_called()
    else:
        check_chunks(chunks, stream, (9, 3))
        assert estimate.call_count == 2


@pytest.mark.parametrize("counts", [(0, 0), (0, 7), (13, 0)])
def test_legacy_zero_interactions_still_reestimates(model, wire, monkeypatch, counts):
    monkeypatch.setattr(model, "get_num_tokens", Mock(side_effect=[9, 3]))
    set_reply(wire, INTERACTIONS, False, report(INTERACTIONS, *counts))
    check_chunks(list(invoke(model, INTERACTIONS, False, False)), False, (9, 3))


@pytest.mark.parametrize("protocol", [GENERATE, INTERACTIONS])
@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("invalid_hop", [None, 1, 2])
def test_continuation_needs_every_hop(
    model, wire, no_estimates, protocol, stream, invalid_hop
):
    for hop in (1, 2):
        usage = report(protocol, hop, 3)
        if invalid_hop == hop:
            del usage[REQUIRED[protocol][0]]
        body = set_reply(wire, protocol, stream, usage)
        if hop == 1:
            last = body[-1] if stream else body
            if protocol == GENERATE:
                last["candidates"][0].update(
                    finishReason="CONTINUATION", continuationToken="YQ=="
                )
            else:
                interaction = last["interaction"] if stream else last
                interaction.update(
                    status="requires_continuation", continuation_token="next"
                )
        if invalid_hop == hop and not stream:
            break
    result = invoke(model, protocol, stream)
    if invalid_hop and not stream:
        with pytest.raises(
            InvokeBadRequestError, match="Upstream response missing billable usage"
        ):
            list(result)
        return
    chunks = list(result)
    assert len(wire[1]) == 2
    assert all(chunk.delta.usage is None for chunk in chunks[:-1])
    assert "".join(c.delta.message.get_text_content() for c in chunks) == "answeranswer"
    usage = chunks[-1].delta.usage
    if invalid_hop:
        assert usage is None
    else:
        assert (usage.prompt_tokens, usage.completion_tokens) == (3, 6)


def test_unfinished_stream_does_not_bill(model, wire, no_estimates):
    wire[0].append([{**candidate("answer"), "usageMetadata": report(GENERATE)}])
    (chunk,) = list(invoke(model, GENERATE, True))
    assert chunk.delta.message.get_text_content() == "answer"
    assert chunk.delta.usage is None


def test_tool_call_and_usage_tail(model, wire, no_estimates):
    parts = [{"functionCall": {"name": "weather", "args": {"city": "Paris"}}}]
    wire[0].append(
        [
            {
                "candidates": [
                    {
                        "content": {"role": "model", "parts": parts},
                        "finishReason": "STOP",
                    }
                ]
            },
            {"usageMetadata": report(GENERATE)},
        ]
    )
    (chunk,) = list(invoke(model, GENERATE, True))
    assert chunk.delta.message.tool_calls[0].function.name == "weather"
    assert chunk.delta.usage.total_tokens == 20
