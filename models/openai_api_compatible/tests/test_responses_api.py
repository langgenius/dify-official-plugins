import pytest
from unittest.mock import MagicMock, patch

from dify_plugin.entities.model.message import (
    SystemPromptMessage,
    UserPromptMessage,
)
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
    creds = {"api_type": "responses"}
    config = model._extract_responses_web_search_config(params, creds)
    assert config is not None
    assert config["type"] == "web_search"
    assert "sources" not in config
    assert config["filters"]["allowed_domains"] == ["openai.com", "github.com"]
    assert config["filters"]["blocked_domains"] == ["reddit.com"]
    assert config["search_context_size"] == "high"
    assert config["user_location"] == {"type": "approximate", "country": "US"}


@pytest.mark.parametrize("value", ["", " ,  "])
def test_blank_web_search_sources_are_omitted(value):
    model = OpenAILargeLanguageModel(model_schemas=[])
    assert model._extract_responses_web_search_config(
        {"web_search": True}, {"web_search_sources": value}
    ) == {"type": "web_search"}


def test_sources_do_not_enable_web_search():
    model = OpenAILargeLanguageModel(model_schemas=[])
    assert model._extract_responses_web_search_config({}, {"web_search_sources": "doubao"}) is None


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
    ("source_credentials", "expected_tool_fields"),
    [
        pytest.param({}, {}, id="legacy-model-without-sources"),
        ({"web_search_sources": "doubao"}, {"sources": ["doubao"]}),
        ({"web_search_sources": " toutiao, ,douyin "}, {"sources": ["toutiao", "douyin"]}),
    ],
)
def test_invoke_routes_to_responses_api(source_credentials, expected_tool_fields):
    model = OpenAILargeLanguageModel(model_schemas=[])
    prompt_messages = [
        SystemPromptMessage(content="You are a helpful assistant."),
        UserPromptMessage(content="Hello"),
    ]
    creds = {
        "api_type": "responses",
        "endpoint_url": "https://api.openai.com/v1",
        "api_key": "sk-test",
        "mode": "chat",
        **source_credentials,
    }
    params = {
        "web_search": True,
        "web_search_allowed_domains": "openai.com",
    }

    mock_client = MagicMock()
    mock_response = MagicMock()
    mock_response.output = [MagicMock(type="message", content="Hello! How can I help you today?")]
    mock_response.usage = MagicMock(input_tokens=10, output_tokens=12)
    mock_client.responses.create.return_value = mock_response

    with patch.object(model, "_create_openai_client", return_value=mock_client):
        result = model._invoke(
            model="gpt-5",
            credentials=creds,
            prompt_messages=prompt_messages,
            model_parameters=params,
            stream=False,
        )

    assert mock_client.responses.create.called
    call_kwargs = mock_client.responses.create.call_args[1]
    assert call_kwargs["model"] == "gpt-5"
    assert call_kwargs["tools"] == [
        {
            "type": "web_search",
            "filters": {"allowed_domains": ["openai.com"]},
            **expected_tool_fields,
        }
    ]
    assert result.message.content == "Hello! How can I help you today?"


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
    mock_response = MagicMock()
    mock_response.output = [MagicMock(type="message", content='{"summary": "test"}')]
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
