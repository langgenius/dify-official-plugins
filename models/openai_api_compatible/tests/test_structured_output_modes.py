import json
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml
from dify_plugin.entities.model import ModelFeature
from dify_plugin.entities.model.message import (
    SystemPromptMessage,
    TextPromptMessageContent,
    UserPromptMessage,
)
from dify_plugin.entities.model.provider import ModelCredentialSchema

from models.llm.llm import OpenAILargeLanguageModel

BASE_INVOKE = (
    "dify_plugin.interfaces.model.openai_compatible.llm."
    "OAICompatLargeLanguageModel._invoke"
)
BASE_CREDENTIALS = {
    "endpoint_url": "https://api.example.com/v1/",
    "api_key": "test-key",
    "mode": "chat",
    "agent_thought_support": "supported",
    "compatibility_mode": "strict",
}


@pytest.mark.parametrize("mode", ["supported", "native", "native_with_prompt"])
def test_enabled_structured_output_modes_advertise_capability(mode: str):
    model = OpenAILargeLanguageModel(model_schemas=[])

    schema = model.get_customizable_model_schema(
        "test-model",
        {**BASE_CREDENTIALS, "structured_output_support": mode},
    )

    assert ModelFeature.STRUCTURED_OUTPUT in schema.features
    parameter_names = [rule.name for rule in schema.parameter_rules]
    assert "response_format" in parameter_names
    assert "json_schema" in parameter_names


def test_disabled_structured_output_does_not_advertise_capability():
    model = OpenAILargeLanguageModel(model_schemas=[])

    schema = model.get_customizable_model_schema(
        "test-model",
        {**BASE_CREDENTIALS, "structured_output_support": "not_supported"},
    )

    assert ModelFeature.STRUCTURED_OUTPUT not in schema.features


def test_legacy_supported_mode_uses_prompt_and_json_object_transport():
    model = OpenAILargeLanguageModel(model_schemas=[])
    prompt_messages = [
        SystemPromptMessage(content="You are helpful."),
        UserPromptMessage(content="Return an answer."),
    ]
    model_parameters = {
        "response_format": "json_schema",
        "json_schema": '{"type":"object","properties":{"answer":{"type":"string"}}}',
    }

    with patch(BASE_INVOKE, return_value=object()) as base_invoke:
        model._invoke(
            model="test-model",
            credentials={**BASE_CREDENTIALS, "structured_output_support": "supported"},
            prompt_messages=prompt_messages,
            model_parameters=model_parameters,
            stream=False,
        )

    forwarded_messages = base_invoke.call_args.args[2]
    forwarded_parameters = base_invoke.call_args.args[3]
    assert forwarded_parameters["response_format"] == "json_object"
    assert "json_schema" not in forwarded_parameters
    assert "JSON Schema:" in forwarded_messages[0].content
    assert forwarded_messages[0].content.endswith("You are helpful.")


@pytest.mark.parametrize(
    ("provided", "expected"),
    [
        ({"type": "object"}, {"name": "llm_response", "schema": {"type": "object"}}),
        (
            {"type": "object", "name": "document"},
            {"name": "llm_response", "schema": {"type": "object", "name": "document"}},
        ),
        (
            {"schema": {"type": "object"}, "strict": True},
            {"name": "llm_response", "schema": {"type": "object"}, "strict": True},
        ),
        (
            {"name": "answer", "schema": {"type": "object"}, "strict": True},
            {"name": "answer", "schema": {"type": "object"}, "strict": True},
        ),
    ],
    ids=["bare", "bare-with-name", "unnamed-wrapper", "named-wrapper"],
)
def test_native_chat_request_sends_named_schema_without_prompt_injection(provided, expected):
    model = OpenAILargeLanguageModel(model_schemas=[])
    with patch("requests.post") as post:
        post.return_value.status_code = 200
        model._invoke(
            model="test-model",
            credentials={**BASE_CREDENTIALS, "structured_output_support": "native"},
            prompt_messages=[SystemPromptMessage(content="You are helpful.")],
            model_parameters={"response_format": "json_schema", "json_schema": json.dumps(provided)},
            stream=True,
        )

    body = json.loads(post.call_args.kwargs["data"])
    assert body["response_format"] == {"type": "json_schema", "json_schema": expected}
    assert body["messages"][0]["content"] == "You are helpful."


SCHEMA = {
    "type": "object",
    "properties": {"score": {"type": "integer", "description": "满意度, 0 to 10"}},
}


@pytest.mark.parametrize("provided", [SCHEMA, {"name": "review", "schema": SCHEMA}])
@pytest.mark.parametrize("system_prompt", ["You are helpful.", None])
def test_native_with_prompt_chat_request_sends_schema_in_both_places(provided, system_prompt):
    model = OpenAILargeLanguageModel(model_schemas=[])
    prompt_messages = [UserPromptMessage(content="Rate this review.")]
    if system_prompt:
        prompt_messages.insert(0, SystemPromptMessage(content=system_prompt))
    with patch("requests.post") as post:
        post.return_value.status_code = 200
        model._invoke(
            model="test-model",
            credentials={**BASE_CREDENTIALS, "structured_output_support": "native_with_prompt"},
            prompt_messages=prompt_messages,
            model_parameters={"response_format": "json_schema", "json_schema": json.dumps(provided)},
            stream=True,
        )

    body = json.loads(post.call_args.kwargs["data"])
    assert body["response_format"]["type"] == "json_schema"
    assert body["response_format"]["json_schema"]["schema"] == SCHEMA
    system, user = body["messages"]
    assert system["role"] == "system"
    assert f"```json\n{json.dumps(SCHEMA, ensure_ascii=False)}\n```" in system["content"]
    assert system["content"].endswith(system_prompt or "```")
    assert user["content"] == "Rate this review."


@pytest.mark.parametrize(
    ("mode", "in_prompt"),
    [("supported", False), ("native", False), ("native_with_prompt", True)],
)
def test_responses_request_includes_schema_in_prompt_only_when_selected(mode, in_prompt):
    model = OpenAILargeLanguageModel(model_schemas=[])
    with (
        patch.object(model, "_create_openai_client") as create_client,
        patch.object(model, "_handle_responses_response"),
    ):
        model._invoke(
            model="test-model",
            credentials={
                **BASE_CREDENTIALS,
                "api_type": "responses",
                "structured_output_support": mode,
            },
            prompt_messages=[SystemPromptMessage(content="You are helpful.")],
            model_parameters={
                "response_format": "json_schema",
                "json_schema": json.dumps({"name": "review", "schema": SCHEMA}),
            },
            stream=False,
        )

    request = create_client.return_value.responses.create.call_args.kwargs
    assert request["text"]["format"]["type"] == "json_schema"
    developer_message = request["input"][0]["content"]
    assert ("JSON Schema:" in developer_message) is in_prompt
    assert developer_message.endswith("You are helpful.")


@pytest.mark.parametrize("mode", ["supported", "native_with_prompt"])
def test_schema_prompt_precedes_system_content_list(mode):
    model = OpenAILargeLanguageModel(model_schemas=[])
    with patch("requests.post") as post:
        post.return_value.status_code = 200
        model._invoke(
            model="test-model",
            credentials={**BASE_CREDENTIALS, "structured_output_support": mode},
            prompt_messages=[
                SystemPromptMessage(content=[TextPromptMessageContent(data="You are helpful.")])
            ],
            model_parameters={"response_format": "json_schema", "json_schema": json.dumps(SCHEMA)},
            stream=True,
        )

    (system,) = json.loads(post.call_args.kwargs["data"])["messages"]
    assert system["role"] == "system"
    assert [part["type"] for part in system["content"]] == ["text", "text"]
    assert "JSON Schema:" in system["content"][0]["text"]
    assert system["content"][1]["text"] == "You are helpful."


@pytest.mark.parametrize("serialized", [True, False])
@pytest.mark.parametrize(
    "json_schema",
    [{"name": "review", "schema": SCHEMA}, {**SCHEMA, "schema": None}],
    ids=["wrapper", "bare-with-null-schema"],
)
def test_native_with_prompt_responses_request_shows_enforced_schema(json_schema, serialized):
    model = OpenAILargeLanguageModel(model_schemas=[])
    with (
        patch.object(model, "_create_openai_client") as create_client,
        patch.object(model, "_handle_responses_response"),
    ):
        model._invoke(
            model="test-model",
            credentials={
                **BASE_CREDENTIALS,
                "api_type": "responses",
                "structured_output_support": "native_with_prompt",
            },
            prompt_messages=[UserPromptMessage(content="Rate this review.")],
            model_parameters={
                "response_format": "json_schema",
                "json_schema": json.dumps(json_schema) if serialized else json_schema,
            },
            stream=False,
        )

    request = create_client.return_value.responses.create.call_args.kwargs
    enforced = request["text"]["format"]["schema"]
    assert enforced["properties"]["score"]["type"] == ["integer", "null"]
    assert json.dumps(enforced, ensure_ascii=False) in request["input"][0]["content"]


def test_native_with_prompt_completion_request_keeps_user_prompt():
    model = OpenAILargeLanguageModel(model_schemas=[])
    with patch("requests.post") as post:
        post.return_value.status_code = 200
        model._invoke(
            model="test-model",
            credentials={
                **BASE_CREDENTIALS,
                "mode": "completion",
                "structured_output_support": "native_with_prompt",
            },
            prompt_messages=[UserPromptMessage(content="Rate this review.")],
            model_parameters={"response_format": "json_schema", "json_schema": json.dumps(SCHEMA)},
            stream=True,
        )

    body = json.loads(post.call_args.kwargs["data"])
    assert body["response_format"]["type"] == "json_schema"
    assert json.dumps(SCHEMA, ensure_ascii=False) in body["prompt"]
    assert body["prompt"].endswith("Rate this review.")


@pytest.mark.parametrize(
    "overrides", [{}, {"api_type": "responses"}, {"mode": "completion"}], ids=str
)
@pytest.mark.parametrize(
    "prompt_messages",
    [
        [UserPromptMessage(content="Rate this review.")],
        [SystemPromptMessage(content="You are helpful.")],
    ],
    ids=["user", "system"],
)
def test_native_with_prompt_does_not_modify_caller_messages(overrides, prompt_messages):
    model = OpenAILargeLanguageModel(model_schemas=[])
    original = [message.model_copy(deep=True) for message in prompt_messages]
    with (
        patch("requests.post") as post,
        patch.object(model, "_create_openai_client"),
        patch.object(model, "_handle_responses_response"),
        patch.object(model, "_handle_generate_response"),
    ):
        post.return_value.status_code = 200
        model._invoke(
            model="test-model",
            credentials={
                **BASE_CREDENTIALS,
                **overrides,
                "structured_output_support": "native_with_prompt",
            },
            prompt_messages=prompt_messages,
            model_parameters={"response_format": "json_schema", "json_schema": json.dumps(SCHEMA)},
            stream=False,
        )

    assert prompt_messages == original


@pytest.mark.parametrize("mode", ["supported", "native", "native_with_prompt"])
def test_plain_text_request_leaves_prompt_unchanged(mode):
    model = OpenAILargeLanguageModel(model_schemas=[])
    prompt_messages = [SystemPromptMessage(content="You are helpful.")]
    with patch(BASE_INVOKE, return_value=object()):
        model._invoke(
            model="test-model",
            credentials={**BASE_CREDENTIALS, "structured_output_support": mode},
            prompt_messages=prompt_messages,
            model_parameters={"response_format": "text"},
            stream=False,
        )

    assert [message.content for message in prompt_messages] == ["You are helpful."]


def test_native_json_schema_is_an_option_for_structured_output_only():
    provider = Path(__file__).resolve().parents[1] / "provider" / "openai_api_compatible.yaml"
    config = yaml.safe_load(provider.read_text(encoding="utf-8"))
    schema = ModelCredentialSchema.model_validate(config["model_credential_schema"])
    options = {
        field.variable: {option.value for option in field.options}
        for field in schema.credential_form_schemas
        if field.options
    }
    assert options["structured_output_support"] == {
        "supported",
        "native",
        "native_with_prompt",
        "not_supported",
    }
    assert options["stream_function_calling"] == {"supported", "not_supported"}
