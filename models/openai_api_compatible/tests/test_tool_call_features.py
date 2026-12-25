"""Unit tests for the function_calling_type -> ModelFeature wiring.

The base SDK declares only ``MULTI_TOOL_CALL`` when function_calling_type is
``tool_call``. Multi-tool-call models also support single tool calls, so the
customizable schema must advertise ``TOOL_CALL`` as well; otherwise consumers
that check for ``TOOL_CALL`` mark the model as incompatible.
"""

from unittest.mock import patch

from dify_plugin.entities.model import (
    AIModelEntity,
    I18nObject,
    ModelFeature,
    ModelType,
)

from models.llm.llm import OpenAILargeLanguageModel

BASE_CREDENTIALS = {
    "endpoint_url": "https://api.example.com/v1/",
    "api_key": "test-key",
    "mode": "chat",
}

SUPER_SCHEMA = (
    "dify_plugin.interfaces.model.openai_compatible.llm."
    "OAICompatLargeLanguageModel.get_customizable_model_schema"
)


def _features(**credentials):
    model = OpenAILargeLanguageModel(model_schemas=[])
    schema = model.get_customizable_model_schema(
        "gemini-3.5-flash-lite",
        {**BASE_CREDENTIALS, **credentials},
    )
    return schema.features or []


def test_tool_call_declares_single_and_multi_tool_call():
    features = _features(function_calling_type="tool_call")

    assert ModelFeature.TOOL_CALL in features
    assert ModelFeature.MULTI_TOOL_CALL in features


def test_tool_call_with_streaming_declares_all_tool_call_features():
    features = _features(
        function_calling_type="tool_call",
        stream_function_calling="supported",
    )

    assert ModelFeature.TOOL_CALL in features
    assert ModelFeature.MULTI_TOOL_CALL in features
    assert ModelFeature.STREAM_TOOL_CALL in features


def test_function_call_declares_only_single_tool_call():
    features = _features(function_calling_type="function_call")

    assert ModelFeature.TOOL_CALL in features
    assert ModelFeature.MULTI_TOOL_CALL not in features


def test_no_call_declares_no_tool_call_features():
    features = _features(function_calling_type="no_call")

    assert ModelFeature.TOOL_CALL not in features
    assert ModelFeature.MULTI_TOOL_CALL not in features


def test_existing_tool_call_feature_is_not_duplicated():
    model = OpenAILargeLanguageModel(model_schemas=[])

    def fake_super(self, model_name, credentials):
        return AIModelEntity(
            model=model_name,
            label=I18nObject(en_US=model_name, zh_Hans=model_name),
            model_type=ModelType.LLM,
            model_properties={},
            features=[ModelFeature.TOOL_CALL, ModelFeature.MULTI_TOOL_CALL],
        )

    with patch(SUPER_SCHEMA, new=fake_super):
        schema = model.get_customizable_model_schema(
            "test-model",
            {**BASE_CREDENTIALS, "function_calling_type": "tool_call"},
        )

    assert schema.features.count(ModelFeature.TOOL_CALL) == 1
