"""Regression tests for predefined-model structured output and prefill handling (issue #4438)."""

import importlib
import json
from unittest.mock import MagicMock, patch

import pytest
from dify_plugin.entities.model.message import (
    AssistantPromptMessage,
    SystemPromptMessage,
    UserPromptMessage,
)

llm_mod = importlib.import_module("models.llm.llm")
Model = llm_mod.BedrockLargeLanguageModel


def _invoke_wrapper(model_family: str, model_name: str, messages: list, params: dict) -> tuple[list, list | None]:
    instance = object.__new__(Model)
    instance._get_model_info = MagicMock(return_value={"model": "mock-model"})
    instance._generate_with_converse = MagicMock(return_value="ok")
    result = instance._code_block_mode_wrapper(
        model_family,
        {"aws_region": "us-east-1"},
        messages,
        {**params, "model_name": model_name},
    )
    assert result == "ok"
    call_args = instance._generate_with_converse.call_args.args
    return call_args[2], call_args[4]


@pytest.mark.parametrize(
    ("model_family", "model_name"),
    [
        ("anthropic claude", "Claude 4.6 Sonnet"),
        ("anthropic claude", "Claude 4.6 Opus"),
        ("anthropic claude", "Claude 4.7 Opus"),
        ("anthropic claude", "Claude 4.8 Opus"),
        ("anthropic claude 5", "Opus 5.5"),
        ("anthropic claude 5", "Sonnet 5.5"),
        ("anthropic claude 5", "Haiku 5.5"),
        ("anthropic claude 5", "Fable 5.1"),
        ("anthropic claude 5", "Opus 5"),
        ("anthropic claude 5", "Sonnet 5"),
        ("anthropic claude 5", "Fable 5"),
    ],
)
def test_predefined_modern_claude_skips_assistant_prefill(model_family: str, model_name: str) -> None:
    messages = [
        SystemPromptMessage(content="Answer in JSON"),
        UserPromptMessage(content="hello"),
    ]
    actual, stop = _invoke_wrapper(model_family, model_name, messages, {"response_format": "JSON"})
    assert isinstance(actual[0], SystemPromptMessage)
    assert "Answer in JSON" in actual[0].content
    assert "valid JSON" in actual[0].content
    assert isinstance(actual[-1], UserPromptMessage)
    assert actual[-1].content == "hello"
    assert not any(isinstance(msg, AssistantPromptMessage) for msg in actual)
    assert stop is not None and "```\n" in stop and "\n```" in stop


def test_predefined_wrapper_without_system_does_not_leak_user_prompt() -> None:
    actual, _ = _invoke_wrapper(
        "anthropic claude",
        "Claude 4.8 Opus",
        [UserPromptMessage(content="private-user-question")],
        {"response_format": "JSON"},
    )
    assert isinstance(actual[0], SystemPromptMessage)
    assert "private-user-question" not in actual[0].content
    assert isinstance(actual[-1], UserPromptMessage)
    assert actual[-1].content == "private-user-question"


def test_predefined_wrapper_empty_messages_does_not_raise() -> None:
    actual, _ = _invoke_wrapper(
        "anthropic claude",
        "Claude 4.8 Opus",
        [],
        {"response_format": "JSON"},
    )
    assert len(actual) == 1
    assert isinstance(actual[0], SystemPromptMessage)


@pytest.mark.parametrize(
    ("model_family", "model_name"),
    [
        ("anthropic claude", "Claude 4.5 Sonnet"),
        ("anthropic claude", "Claude 4.0 Sonnet"),
        ("anthropic claude", "Claude 4.0 Opus"),
        ("anthropic claude", "Claude 3.7 Sonnet"),
        ("anthropic claude", "Claude 3.5 Sonnet"),
        ("anthropic claude", "Claude 3 Sonnet"),
    ],
)
def test_predefined_legacy_claude_keeps_assistant_prefill(model_family: str, model_name: str) -> None:
    actual, _ = _invoke_wrapper(
        model_family,
        model_name,
        [UserPromptMessage(content="hello")],
        {"response_format": "JSON"},
    )
    assert isinstance(actual[-1], AssistantPromptMessage)
    assert actual[-1].content == "\n```JSON"


def test_profile_claude_4_0_with_date_suffix_keeps_assistant_prefill() -> None:
    instance = object.__new__(Model)
    instance._get_model_info = MagicMock(return_value={"model": "profile"})
    instance._generate_with_converse = MagicMock(return_value="ok")
    with patch.object(
        llm_mod,
        "get_inference_profile_info",
        return_value={"models": [{"modelArn": "arn:aws:bedrock:us-east-1::foundation-model/anthropic.claude-sonnet-4-20250514-v1:0"}]},
    ):
        instance._invoke(
            "custom",
            {"inference_profile_id": "profile"},
            [UserPromptMessage(content="hello")],
            {"response_format": "json"},
        )
    actual = instance._generate_with_converse.call_args.args[2]
    assert isinstance(actual[-1], AssistantPromptMessage)


@pytest.mark.parametrize("with_response_format", [False, True])
def test_direct_invoke_predefined_json_schema_forwards_to_converse_output_config(with_response_format: bool) -> None:
    schema = {
        "name": "person",
        "schema": {
            "type": "object",
            "properties": {"name": {"type": "string"}},
            "required": ["name"],
        },
    }
    params = {"model_name": "Claude 4.8 Opus", "cross-region": "global", "json_schema": schema}
    if with_response_format:
        params["response_format"] = "JSON"

    client = MagicMock()
    client.converse.side_effect = RuntimeError("request captured")
    instance = object.__new__(Model)
    with (
        patch.object(llm_mod, "get_bedrock_client", return_value=client),
        pytest.raises(RuntimeError, match="request captured"),
    ):
        instance._invoke(
            "anthropic claude",
            {"aws_region": "us-east-1"},
            [UserPromptMessage(content="hello")],
            params,
            stream=False,
        )

    request = client.converse.call_args.kwargs
    assert request["outputConfig"] == {
        "textFormat": {
            "type": "json_schema",
            "structure": {
                "jsonSchema": {
                    "schema": json.dumps(schema["schema"]),
                    "name": "person",
                }
            },
        }
    }
