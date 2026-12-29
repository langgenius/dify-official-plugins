"""Check response formatting with real SDK parameter filtering for inference profiles."""

import json
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
import yaml
from dify_plugin.entities.model import AIModelEntity
from dify_plugin.entities.model.message import SystemPromptMessage, UserPromptMessage

from models.llm.llm import BedrockLargeLanguageModel

PROFILE_ARN = "arn:aws:bedrock:us-east-1:123456789012:application-inference-profile/example"


def invoke_profile(model_id, *, family="anthropic-claude", messages=None, **params):
    path = Path(__file__).parents[1] / "models" / "llm" / f"{family}.yaml"
    schema = AIModelEntity.model_validate(yaml.safe_load(path.read_text()))
    profile = {
        "inferenceProfileArn": PROFILE_ARN,
        "models": [{"modelArn": f"arn:aws:bedrock:us-east-1::foundation-model/{model_id}"}],
    }
    client = Mock()
    client.converse_stream.return_value = {"stream": []}
    with (
        patch("models.llm.llm.get_inference_profile_info", return_value=profile),
        patch("models.llm.llm.get_bedrock_client", return_value=client),
    ):
        list(
            BedrockLargeLanguageModel([schema]).invoke(
                model="custom",
                credentials={"aws_region": "us-east-1", "inference_profile_id": "example"},
                prompt_messages=messages or [UserPromptMessage(content="hello")],
                model_parameters={"response_format": "JSON", **params},
            )
        )
    request = client.converse_stream.call_args.kwargs
    assert request["modelId"] == PROFILE_ARN
    return request


@pytest.mark.parametrize(
    "model_id",
    [
        "anthropic.claude-sonnet-4-6",
        "anthropic.claude-opus-4-6-v1",
        "anthropic.claude-4-6-sonnet",
    ],
)
def test_modern_profile_does_not_append_assistant_prefill(model_id):
    messages = [
        SystemPromptMessage(content="Extract the city."),
        UserPromptMessage(content="hello"),
    ]
    request = invoke_profile(model_id, messages=messages)
    assert request["messages"][-1]["role"] == "user"
    system = request["system"][0]["text"]
    assert "Extract the city." in system and "JSON" in system
    assert "stopSequences" not in request["inferenceConfig"]


@pytest.mark.parametrize(
    "model_id",
    ["anthropic.claude-3-sonnet-20240229-v1:0", "anthropic.claude-sonnet-4-20250514-v1:0"],
)
def test_legacy_profile_keeps_prefill(model_id):
    request = invoke_profile(model_id)
    assert request["messages"][-1] == {"role": "assistant", "content": [{"text": "\n```JSON"}]}


def test_no_system_does_not_duplicate_user_prompt():
    request = invoke_profile("anthropic.claude-sonnet-4-6")
    assert "hello" not in request["system"][0]["text"]
    assert request["messages"] == [{"role": "user", "content": [{"text": "hello"}]}]


def test_native_schema_keeps_precedence():
    schema = {"type": "object"}
    request = invoke_profile("anthropic.claude-sonnet-4-6", json_schema=json.dumps(schema))
    native = request["outputConfig"]["textFormat"]["structure"]["jsonSchema"]
    assert json.loads(native["schema"]) == schema
    assert "system" not in request
    assert "stopSequences" not in request["inferenceConfig"]


@pytest.mark.parametrize(
    "family,model_id",
    [
        ("amazon-nova", "amazon.nova-pro-v1:0"),
        ("anthropic-claude-5", "anthropic.claude-haiku-5-5"),
        ("anthropic-claude-5", "anthropic.claude-sonnet-5-5"),
        ("anthropic-claude-5", "global.anthropic.claude-opus-5-5"),
    ],
)
def test_profiles_without_a_format_parameter_keep_the_original_messages(family, model_id):
    request = invoke_profile(model_id, family=family)
    assert "system" not in request
    assert request["messages"] == [{"role": "user", "content": [{"text": "hello"}]}]
    assert "stopSequences" not in request["inferenceConfig"]
