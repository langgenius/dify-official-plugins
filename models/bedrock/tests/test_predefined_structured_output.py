"""Exercise Bedrock's real model rules and SDK routing up to the Converse request."""

import json
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
import yaml
from dify_plugin.entities.model import AIModelEntity
from dify_plugin.entities.model.message import (
    AssistantPromptMessage,
    SystemPromptMessage,
    TextPromptMessageContent,
    UserPromptMessage,
)

from models.llm.llm import BedrockLargeLanguageModel


def request_for(
    model_name, *, family="anthropic-claude", messages=None, stream=False, stop=None, **params
):
    path = Path(__file__).parents[1] / "models" / "llm" / f"{family}.yaml"
    schema = AIModelEntity.model_validate(yaml.safe_load(path.read_text()))
    llm = BedrockLargeLanguageModel([schema])
    client = Mock()
    client.converse.return_value = {
        "output": {"message": {"content": [{"text": "{}"}]}},
        "usage": {"inputTokens": 3, "outputTokens": 1},
        "stopReason": "end_turn",
    }
    client.converse_stream.return_value = {
        "stream": [{"contentBlockDelta": {"contentBlockIndex": 0, "delta": {"text": "{}"}}}]
    }
    if messages is None:
        messages = [UserPromptMessage(content="hello")]
    with patch("models.llm.llm.get_bedrock_client", return_value=client):
        list(
            llm.invoke(
                model=schema.model,
                credentials={"aws_region": "us-east-1"},
                prompt_messages=messages,
                model_parameters={"model_name": model_name, **params},
                stop=stop,
                stream=stream,
            )
        )
    return (client.converse_stream if stream else client.converse).call_args.kwargs


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize(
    "name", ["Claude 4.6 Sonnet", "Claude 4.6 Opus", "Claude 4.7 Opus", "Claude 4.8 Opus"]
)
def test_json_ends_with_the_real_user_turn(name, stream):
    messages = [
        SystemPromptMessage(content="Extract the city."),
        UserPromptMessage(content="First"),
        AssistantPromptMessage(content="Paris"),
        UserPromptMessage(content="Second"),
    ]
    stop = ["END"]
    request = request_for(name, messages=messages, stream=stream, stop=stop, response_format="JSON")
    assert [msg["role"] for msg in request["messages"]] == ["user", "assistant", "user"]
    assert request["messages"][1]["content"] == [{"text": "Paris"}]
    assert request["messages"][-1]["content"] == [{"text": "Second"}]
    system = request["system"][0]["text"]
    assert "Extract the city." in system and "JSON" in system
    assert request["inferenceConfig"]["stopSequences"] == ["END"]
    assert stop == ["END"]
    assert "outputConfig" not in request


@pytest.mark.parametrize("name", ["Claude 3.5 Sonnet", "Claude 4.0 Opus", "Claude 4.5 Sonnet"])
def test_older_claude_keeps_the_prefill_and_closing_stops(name):
    stop = ["END"]
    request = request_for(name, stop=stop, response_format="JSON")
    assert request["messages"][-1] == {"role": "assistant", "content": [{"text": "\n```JSON"}]}
    assert request["inferenceConfig"]["stopSequences"] == ["END", "```\n", "\n```"]
    assert stop == ["END"]


def test_thinking_disables_prefill_even_on_older_claude():
    request = request_for("Claude 4.5 Sonnet", reasoning_type=True, response_format="JSON")
    assert request["messages"][-1]["role"] == "user"
    assert "stopSequences" not in request["inferenceConfig"]


def test_non_claude_keeps_existing_prefill():
    request = request_for("Qwen3 32B", family="qwen", response_format="JSON")
    assert request["messages"][-1]["role"] == "assistant"


def test_no_system_does_not_promote_a_user_message():
    request = request_for("Claude 4.8 Opus", response_format="JSON")
    assert "hello" not in request["system"][0]["text"]
    assert request["messages"] == [{"role": "user", "content": [{"text": "hello"}]}]


def test_preserve_text_blocks_and_literal_placeholders():
    messages = [
        SystemPromptMessage(
            content=[
                TextPromptMessageContent(data="Keep {{block}}."),
                TextPromptMessageContent(data="Use metric units."),
            ]
        ),
        UserPromptMessage(content="hello"),
    ]
    request = request_for("Claude 4.8 Opus", messages=messages, response_format="XML")
    system = request["system"][0]["text"]
    assert "Keep {{block}}." in system and "Use metric units." in system and "XML" in system
    assert "stopSequences" not in request["inferenceConfig"]


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("extra", [{}, {"response_format": "JSON"}])
def test_explicit_json_schema_takes_priority(stream, extra):
    schema = {"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]}
    request = request_for(
        "Claude 4.8 Opus",
        stream=stream,
        json_schema=json.dumps({"name": "place", "schema": schema}),
        **extra,
    )
    config = request["outputConfig"]["textFormat"]
    assert config["type"] == "json_schema"
    native = config["structure"]["jsonSchema"]
    assert native["name"] == "place"
    assert json.loads(native["schema"]) == schema
    assert "system" not in request
    assert "stopSequences" not in request["inferenceConfig"]
    assert request["messages"][-1]["role"] == "user"
