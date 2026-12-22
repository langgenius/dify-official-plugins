"""Claude 4.6+ predefined models must not get the code-block JSON prefill.

Dify asks for prompt-based JSON (``response_format``) whenever a model does not
advertise ``structured-output``. The code-block wrapper answers that by appending
an assistant prefill, which Claude 4.6 and newer reject with "This model does not
support assistant message prefill. The conversation must end with a user message."
"""

import importlib
from unittest.mock import MagicMock

import pytest
from dify_plugin.entities.model.message import (
    AssistantPromptMessage,
    SystemPromptMessage,
    UserPromptMessage,
)

mod = importlib.import_module("models.llm.llm")
Model = mod.BedrockLargeLanguageModel


def run_predefined(model, model_name, params=None):
    """Drive the predefined-model path of the code-block wrapper and return the messages sent."""
    instance = object.__new__(Model)
    instance._get_model_info = MagicMock(return_value={"model": "predefined"})
    instance._generate_with_converse = MagicMock(return_value="ok")
    messages = [SystemPromptMessage(content="Answer in JSON"), UserPromptMessage(content="hello")]
    instance._code_block_mode_wrapper(
        model,
        {"aws_region": "us-east-1"},
        messages,
        {"response_format": "json", "model_name": model_name, **(params or {})},
        stream=False,
    )
    return instance._generate_with_converse.call_args.args[2]


@pytest.mark.parametrize(
    "model_name",
    ["Claude 4.6 Sonnet", "Claude 4.6 Opus", "Claude 4.7 Opus", "Claude 4.8 Opus"],
)
def test_predefined_claude_46_and_newer_has_no_prefill(model_name):
    actual = run_predefined("anthropic claude", model_name)
    assert isinstance(actual[-1], UserPromptMessage)
    assert not any(isinstance(message, AssistantPromptMessage) for message in actual)


@pytest.mark.parametrize("model_name", ["Opus 5.5", "Sonnet 5.5", "Opus 5", "Fable 5.1"])
def test_predefined_claude5_has_no_prefill(model_name):
    actual = run_predefined("anthropic claude 5", model_name)
    assert isinstance(actual[-1], UserPromptMessage)
    assert not any(isinstance(message, AssistantPromptMessage) for message in actual)


@pytest.mark.parametrize(
    "model,model_name",
    [
        ("anthropic claude", "Claude 4.5 Sonnet"),
        ("anthropic claude", "Claude 4.5 Opus"),
        ("anthropic claude", "Claude 3.5 Sonnet"),
        ("anthropic claude", "Claude 3 Sonnet"),
    ],
)
def test_predefined_older_claude_keeps_prefill(model, model_name):
    actual = run_predefined(model, model_name)
    assert isinstance(actual[-1], AssistantPromptMessage)
    assert actual[-1].content == "\n```json"


@pytest.mark.parametrize(
    "model,model_name",
    [("amazon nova", "Nova Pro V1"), ("meta", "Llama 3.1 70B Instruct")],
)
def test_predefined_non_claude_keeps_prefill(model, model_name):
    actual = run_predefined(model, model_name)
    assert isinstance(actual[-1], AssistantPromptMessage)


def test_predefined_claude46_still_carries_the_json_instructions():
    actual = run_predefined("anthropic claude", "Claude 4.8 Opus")
    assert isinstance(actual[0], SystemPromptMessage)
    assert "Answer in JSON" in actual[0].content
    assert "valid json" in actual[0].content


def test_predefined_claude46_still_stops_on_the_closing_fence():
    instance = object.__new__(Model)
    instance._get_model_info = MagicMock(return_value={"model": "predefined"})
    instance._generate_with_converse = MagicMock(return_value="ok")
    instance._code_block_mode_wrapper(
        "anthropic claude",
        {"aws_region": "us-east-1"},
        [SystemPromptMessage(content="Answer in JSON"), UserPromptMessage(content="hello")],
        {"response_format": "json", "model_name": "Claude 4.8 Opus"},
        stream=False,
    )
    stop = instance._generate_with_converse.call_args.args[4]
    assert "```\n" in stop
    assert "\n```" in stop
