import json
from functools import partial
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import httpx
import pytest
from dify_plugin.entities.model.message import (
    SystemPromptMessage,
    UserPromptMessage,
)
from dify_plugin.errors.model import (
    InvokeBadRequestError,
    InvokeConnectionError,
    InvokeServerUnavailableError,
)
from openai import OpenAI

from models.llm.llm import OpenAILargeLanguageModel


def test_normalize_domains():
    raw = "https://openai.com, github.com/test, https://docs.dify.ai:443, openai.com"
    normalized = OpenAILargeLanguageModel._normalize_domains(raw)
    assert normalized == ["openai.com", "github.com", "docs.dify.ai"]


def test_extract_responses_web_search_config():
    model = OpenAILargeLanguageModel(model_schemas=[])
    params = {
        "web_search": True,
        "web_search_allowed_domains": "openai.com, github.com",
        "web_search_blocked_domains": "reddit.com",
        "web_search_context_size": "high",
        "web_search_user_country": "US",
    }
    creds = {"api_type": "responses", "web_search_sources": "doubao"}
    config = model._extract_responses_web_search_config(params, creds)
    assert config is not None
    assert config["type"] == "web_search"
    assert config["sources"] == ["doubao"]
    assert config["filters"]["allowed_domains"] == ["openai.com", "github.com"]
    assert config["filters"]["blocked_domains"] == ["reddit.com"]
    assert config["search_context_size"] == "high"
    assert config["user_location"] == {"type": "approximate", "country": "US"}


def test_responses_api_schema_rules():
    model = OpenAILargeLanguageModel(model_schemas=[])
    creds = {
        "api_type": "responses",
        "mode": "chat",
        "context_size": "4096",
    }
    schema = model.get_customizable_model_schema("gpt-5", creds)
    param_names = [rule.name for rule in schema.parameter_rules]
    assert "web_search" in param_names
    assert "web_search_allowed_domains" in param_names
    assert "web_search_blocked_domains" in param_names
    assert "web_search_context_size" in param_names
    assert "web_search_user_country" in param_names


def test_chat_completions_schema_rules_without_responses():
    model = OpenAILargeLanguageModel(model_schemas=[])
    # When api_type is chat_completions and web_search_support is not_supported
    creds = {
        "api_type": "chat_completions",
        "web_search_support": "not_supported",
        "mode": "chat",
        "context_size": "4096",
    }
    schema = model.get_customizable_model_schema("gpt-5", creds)
    param_names = [rule.name for rule in schema.parameter_rules]
    assert "web_search" not in param_names
    assert "web_search_allowed_domains" not in param_names
    assert "web_search_blocked_domains" not in param_names
    assert "web_search_context_size" not in param_names
    assert "web_search_user_country" not in param_names

    # When web_search_support is tool_standard but api_type is chat_completions
    creds["web_search_support"] = "tool_standard"
    schema2 = model.get_customizable_model_schema("gpt-5", creds)
    param_names2 = [rule.name for rule in schema2.parameter_rules]
    assert "web_search" in param_names2
    # Domain filtering should NOT appear because api_type is NOT responses
    assert "web_search_allowed_domains" not in param_names2
    assert "web_search_blocked_domains" not in param_names2
    assert "web_search_context_size" not in param_names2
    assert "web_search_user_country" not in param_names2


@pytest.mark.parametrize(
    ("setting", "enabled", "expected_tools"),
    [
        (None, True, [{"type": "web_search"}]),
        ("", True, [{"type": "web_search"}]),
        (" ,  ", True, [{"type": "web_search"}]),
        ("doubao", True, [{"type": "web_search", "sources": ["doubao"]}]),
        (" toutiao, ,douyin ", True, [{"type": "web_search", "sources": ["toutiao", "douyin"]}]),
        ("doubao", False, None),
    ],
)
def test_responses_web_search_request(setting, enabled, expected_tools):
    model = OpenAILargeLanguageModel(model_schemas=[])
    creds = {
        "api_type": "responses",
        "endpoint_url": "https://gateway.example/api/v3",
        "api_key": "sk-test",
        "mode": "chat",
    }
    if setting is not None:
        creds["web_search_sources"] = setting

    # Check the serialized request because sources is a provider extension.
    sent = []

    def respond(request):
        sent.append(request)
        return httpx.Response(
            200,
            json={
                "status": "completed",
                "output": [{"type": "message", "content": [{"type": "output_text", "text": "Hi"}]}],
                "usage": {"input_tokens": 10, "output_tokens": 12},
            },
        )

    with (
        httpx.Client(transport=httpx.MockTransport(respond)) as http,
        patch("models.llm.llm.OpenAI", partial(OpenAI, http_client=http)),
    ):
        [chunk] = model.invoke(
            model="test-model",
            credentials=creds,
            prompt_messages=[
                SystemPromptMessage(content="You are a helpful assistant."),
                UserPromptMessage(content="Hello"),
            ],
            model_parameters={"web_search": enabled},
            stream=False,
        )

    [request] = sent
    assert request.url.path == "/api/v3/responses"
    body = json.loads(request.content)
    assert body["model"] == "test-model"
    assert body.get("tools") == expected_tools
    assert chunk.delta.message.content == "Hi"


def test_adapt_schema_for_structured_outputs():
    raw_schema = {
        "type": "object",
        "properties": {
            "title": {"type": "string"},
            "summary": {"type": "string"},
            "tags": {
                "type": "array",
                "items": {"type": "object", "properties": {"tag_name": {"type": "string"}}},
            },
        },
        "required": ["title"],
    }

    adapted = OpenAILargeLanguageModel._adapt_schema_for_structured_outputs(raw_schema)

    assert adapted["additionalProperties"] is False
    assert set(adapted["required"]) == {"title", "summary", "tags"}
    assert adapted["properties"]["summary"]["type"] == ["string", "null"]
    # Check nested item
    assert adapted["properties"]["tags"]["items"]["additionalProperties"] is False
    assert adapted["properties"]["tags"]["items"]["required"] == ["tag_name"]


def test_invoke_responses_api_with_json_schema():
    model = OpenAILargeLanguageModel(model_schemas=[])
    prompt_messages = [
        UserPromptMessage(content="Summarize this"),
    ]
    creds = {
        "api_type": "responses",
        "endpoint_url": "https://api.openai.com/v1",
        "api_key": "sk-test",
        "mode": "chat",
    }
    params = {
        "response_format": "json_schema",
        "json_schema": {
            "name": "llm_response",
            "schema": {"type": "object", "properties": {"summary": {"type": "string"}}},
        },
    }

    mock_client = MagicMock()
    mock_response = SimpleNamespace(status="completed")
    mock_response.output = [SimpleNamespace(type="message", content='{"summary": "test"}')]
    mock_response.usage = MagicMock(input_tokens=10, output_tokens=12)
    mock_client.responses.create.return_value = mock_response

    with patch.object(model, "_create_openai_client", return_value=mock_client):
        result = model._invoke(
            model="gpt-5.4-mini",
            credentials=creds,
            prompt_messages=prompt_messages,
            model_parameters=params,
            stream=False,
        )

    assert result.message.content == '{"summary": "test"}'
    call_kwargs = mock_client.responses.create.call_args[1]
    assert "text" in call_kwargs
    text_format = call_kwargs["text"]["format"]
    assert text_format["type"] == "json_schema"
    assert text_format["name"] == "llm_response"
    assert text_format["schema"]["additionalProperties"] is False
    assert text_format["schema"]["required"] == ["summary"]


def test_responses_stream_completes_with_upstream_usage():
    model = OpenAILargeLanguageModel(model_schemas=[])
    response = SimpleNamespace(
        status="completed", output=[], usage=SimpleNamespace(input_tokens=81, output_tokens=42)
    )
    events = [
        SimpleNamespace(type="response.output_text.delta", delta="Done."),
        SimpleNamespace(
            type="response.output_item.done",
            item=SimpleNamespace(
                type="function_call", call_id="call_1", name="probe", arguments="{}"
            ),
        ),
        SimpleNamespace(type="response.output_text.delta", delta="After."),
        SimpleNamespace(type="response.completed", response=response),
    ]
    chunks = list(model._handle_responses_stream_response("test-model", {}, events, []))
    assert chunks[0].delta.message.content == "Done."
    assert chunks[1].delta.message.tool_calls[0].function.name == "probe"
    assert chunks[-1].delta.finish_reason == "stop"
    assert chunks[-1].delta.message.content == "After."
    assert chunks[-1].delta.usage.prompt_tokens == 81
    assert chunks[-1].delta.usage.completion_tokens == 42


@pytest.mark.parametrize(
    ("event_type", "status", "exception", "message"),
    [
        ("response.incomplete", "incomplete", InvokeBadRequestError, "max_output_tokens"),
        ("response.completed", "incomplete", InvokeBadRequestError, "max_output_tokens"),
        ("response.failed", "failed", InvokeServerUnavailableError, "failed"),
        ("response.cancelled", "cancelled", InvokeServerUnavailableError, "cancelled"),
        ("response.completed", None, InvokeConnectionError, "completed response"),
        ("error", None, InvokeServerUnavailableError, "failed"),
        (None, None, InvokeConnectionError, "without a terminal event"),
    ],
)
def test_responses_stream_does_not_finish_or_release_tools_on_failure(
    event_type,
    status,
    exception,
    message,
):
    model = OpenAILargeLanguageModel(model_schemas=[])
    events = [
        SimpleNamespace(type="response.output_text.delta", delta='{"value":"partial"}'),
        SimpleNamespace(
            type="response.output_item.done",
            item=SimpleNamespace(
                type="function_call", call_id="call_1", name="probe", arguments="{}"
            ),
        ),
    ]
    if event_type is not None:
        response = SimpleNamespace(
            status=status, incomplete_details=SimpleNamespace(reason="max_output_tokens")
        )
        events.append(SimpleNamespace(type=event_type, response=response))
    chunks = model._handle_responses_stream_response("test-model", {}, events, [])
    assert next(chunks).delta.message.content == '{"value":"partial"}'
    with pytest.raises(exception, match=message):
        next(chunks)


def test_responses_non_stream_does_not_accept_incomplete_output():
    model = OpenAILargeLanguageModel(model_schemas=[])
    response = SimpleNamespace(
        status="incomplete",
        incomplete_details=SimpleNamespace(reason="max_output_tokens"),
    )
    with patch.object(model, "_create_openai_client") as client:
        client.return_value.responses.create.return_value = response
        with pytest.raises(InvokeBadRequestError, match="max_output_tokens"):
            list(
                model.invoke(
                    model="test-model",
                    credentials={"api_type": "responses", "mode": "chat"},
                    prompt_messages=[UserPromptMessage(content="Hello")],
                    stream=False,
                )
            )


def test_responses_parallel_calls_use_completed_arguments_once():
    model = OpenAILargeLanguageModel(model_schemas=[])
    calls = [
        SimpleNamespace(
            type="function_call",
            id=f"fc_{i}",
            call_id=f"call_{i}",
            name="lookup",
            arguments=f'{{"n":{i}}}',
            status="completed",
        )
        for i in (1, 2)
    ]
    events = [SimpleNamespace(type="response.output_item.added", item=call) for call in calls]
    events.extend(
        SimpleNamespace(
            type="response.function_call_arguments.delta", item_id=call.id, delta=call.arguments
        )
        for call in calls
    )
    events.extend(SimpleNamespace(type="response.output_item.done", item=call) for call in calls)
    # One gateway omits the final arguments, another repeats the same call.
    first = SimpleNamespace(**{**vars(calls[0]), "arguments": ""})
    terminal = SimpleNamespace(status="completed", output=[first, calls[1], calls[1]])
    events.append(SimpleNamespace(type="response.completed", response=terminal))
    chunks = model._handle_responses_stream_response("test-model", {}, events, [])
    received = [call for chunk in chunks for call in chunk.delta.message.tool_calls]
    assert [(call.id, call.function.arguments) for call in received] == [
        ("call_1", '{"n":1}'),
        ("call_2", '{"n":2}'),
    ]


@pytest.mark.parametrize(
    ("event", "partial", "expected"),
    [
        ("response.output_text.delta", "Do", "Done."),
        ("response.reasoning_summary_text.delta", "Pl", "<think>\nPlan\n</think>Done."),
    ],
)
def test_responses_completed_event_supplies_missing_text_before_calls(event, partial, expected):
    model = OpenAILargeLanguageModel(model_schemas=[])
    output = [
        SimpleNamespace(type="message", content="Done."),
        SimpleNamespace(type="function_call", call_id="call_1", name="lookup", arguments="{}"),
    ]
    if event == "response.reasoning_summary_text.delta":
        output.insert(0, SimpleNamespace(type="reasoning", summary=[SimpleNamespace(text="Plan")]))
    events = [
        SimpleNamespace(type=event, delta=partial),
        SimpleNamespace(
            type="response.completed", response=SimpleNamespace(status="completed", output=output)
        ),
    ]
    chunks = list(model._handle_responses_stream_response("test-model", {}, events, []))
    assert "".join(chunk.delta.message.content for chunk in chunks[:-2]) == expected
    assert chunks[-2].delta.message.tool_calls[0].id == "call_1"
    assert chunks[-1].delta.finish_reason == "stop"


@pytest.mark.parametrize("item_type", ["message", "function_call"])
@pytest.mark.parametrize("only_done", [False, True])
def test_responses_incomplete_output_item_blocks_all_calls(item_type, only_done):
    model = OpenAILargeLanguageModel(model_schemas=[])
    output = [
        SimpleNamespace(type="function_call", call_id="call_1", name="lookup", arguments="{}"),
        SimpleNamespace(type=item_type, status="incomplete"),
    ]
    events = (
        [SimpleNamespace(type="response.output_item.done", item=item) for item in output]
        if only_done
        else []
    )
    response = SimpleNamespace(status="completed", output=[] if only_done else output)
    events.append(SimpleNamespace(type="response.completed", response=response))
    chunks = model._handle_responses_stream_response("test-model", {}, events, [])
    with pytest.raises(InvokeBadRequestError, match="incomplete"):
        next(chunks)


@pytest.mark.parametrize(
    ("reported", "expected"),
    [
        (
            {
                "input_tokens": None,
                "output_tokens": None,
                "prompt_tokens": 37,
                "completion_tokens": 21,
            },
            (37, 21),
        ),
        ({"input_tokens": 0, "output_tokens": 0}, (0, 0)),
        ({"input_tokens": 12}, (12, 7)),
    ],
)
def test_responses_usage_preserves_each_reported_count(reported, expected):
    model = OpenAILargeLanguageModel(model_schemas=[])
    response = SimpleNamespace(status="completed", output=[], usage=SimpleNamespace(**reported))
    with patch.object(model, "_num_tokens_from_string", return_value=7):
        result = model._handle_responses_response("test-model", {}, response, [])
    assert (result.usage.prompt_tokens, result.usage.completion_tokens) == expected


@pytest.mark.parametrize(
    ("endpoint_url", "expected"),
    [
        ("https://api.openai.com/v1", "https://api.openai.com/v1"),
        ("https://api.openai.com/v1/", "https://api.openai.com/v1"),
        ("https://gateway.example.com", "https://gateway.example.com/v1"),
        ("https://gateway.example.com/openai", "https://gateway.example.com/openai/v1"),
        # Versioned bases other than /v1 must be kept as given (e.g. Volcengine Ark).
        ("https://ark.cn-beijing.volces.com/api/v3", "https://ark.cn-beijing.volces.com/api/v3"),
        ("https://ark.cn-beijing.volces.com/api/v3/", "https://ark.cn-beijing.volces.com/api/v3"),
        ("https://gateway.example.com/v2", "https://gateway.example.com/v2"),
    ],
)
def test_create_openai_client_base_url(endpoint_url, expected):
    model = OpenAILargeLanguageModel(model_schemas=[])
    client = model._create_openai_client({"api_key": "k", "endpoint_url": endpoint_url})
    assert str(client.base_url).rstrip("/") == expected
