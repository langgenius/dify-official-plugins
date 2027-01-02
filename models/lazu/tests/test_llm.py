from unittest.mock import Mock

import pytest
from dify_plugin.entities.model.message import UserPromptMessage
from dify_plugin.errors.model import InvokeError

from models.llm.llm import LazuLargeLanguageModel
from provider.lazu import LazuModelProvider

TOOL_CALL = {
    "id": "call_lazu_1",
    "type": "function",
    "function": {"name": "lookup_budget", "arguments": '{"key":"prod"}'},
}


def _response(choice: dict, usage: dict | None = None) -> Mock:
    payload = {"id": "chatcmpl-lazu", "model": "deepseek-flash", "choices": [choice]}
    if usage is not None:
        payload["usage"] = usage
    resp = Mock()
    resp.json.return_value = payload
    return resp


def _handle(response: Mock, **credentials):
    model = LazuLargeLanguageModel(model_schemas=[])
    return model._handle_generate_response(
        model="deepseek-flash",
        credentials={"mode": "chat", **credentials},
        response=response,
        prompt_messages=[UserPromptMessage(content="hello")],
    )


def test_provider_class_instantiates() -> None:
    assert LazuModelProvider(provider_schemas=[], model_factory=Mock()) is not None


def test_resolved_credentials_default_endpoint_and_mode() -> None:
    model = LazuLargeLanguageModel(model_schemas=[])
    resolved = model._resolved_credentials("deepseek-flash", {"api_key": "test-placeholder"})
    assert resolved["endpoint_url"] == "https://api.lazu.ai/v1"
    assert resolved["mode"] == "chat"


def test_handle_generate_response_with_tool_calls_only() -> None:
    usage = {"prompt_tokens": 12, "completion_tokens": 8, "total_tokens": 20}
    result = _handle(
        _response(
            {"message": {"role": "assistant", "content": None, "tool_calls": [TOOL_CALL]}}, usage
        ),
        function_calling_type="tool_call",
    )
    assert result.message.content == ""
    assert len(result.message.tool_calls) == 1
    assert result.message.tool_calls[0].id == "call_lazu_1"
    assert result.message.tool_calls[0].function.name == "lookup_budget"
    assert result.usage.prompt_tokens == 12
    assert result.usage.completion_tokens == 8


@pytest.mark.parametrize("choices", [[], None])
def test_handle_generate_response_empty_choices(choices) -> None:
    resp = Mock()
    resp.json.return_value = {"id": "chatcmpl-lazu", "choices": choices}
    with pytest.raises(InvokeError, match="without choices"):
        _handle(resp)
