from dify_plugin.entities.model.message import (
    AssistantPromptMessage,
    ToolPromptMessage,
)
from models.llm.llm import XinferenceAILargeLanguageModel


def make_model() -> XinferenceAILargeLanguageModel:
    return XinferenceAILargeLanguageModel.__new__(XinferenceAILargeLanguageModel)


def test_assistant_tool_calls_are_preserved_in_openai_format() -> None:
    model = make_model()
    tool_calls = [
        AssistantPromptMessage.ToolCall(
            id="call_weather",
            type="function",
            function=AssistantPromptMessage.ToolCall.ToolCallFunction(
                name="get_weather",
                arguments='{"city": "Paris"}',
            ),
        ),
        AssistantPromptMessage.ToolCall(
            id="call_time",
            type="function",
            function=AssistantPromptMessage.ToolCall.ToolCallFunction(
                name="get_time",
                arguments='{"timezone": "UTC"}',
            ),
        ),
    ]
    message = AssistantPromptMessage(content="", tool_calls=tool_calls)

    converted = model._convert_prompt_message_to_dict(message)

    assert converted == {
        "role": "assistant",
        "content": "",
        "tool_calls": [
            {
                "id": "call_weather",
                "type": "function",
                "function": {
                    "name": "get_weather",
                    "arguments": '{"city": "Paris"}',
                },
            },
            {
                "id": "call_time",
                "type": "function",
                "function": {
                    "name": "get_time",
                    "arguments": '{"timezone": "UTC"}',
                },
            },
        ],
    }


def test_tool_response_keeps_the_matching_tool_call_id() -> None:
    model = make_model()
    message = ToolPromptMessage(
        content="Sunny, 22 C",
        tool_call_id="call_weather",
        name="get_weather",
    )

    converted = model._convert_prompt_message_to_dict(message)

    assert converted == {
        "tool_call_id": "call_weather",
        "role": "tool",
        "content": "Sunny, 22 C",
        "name": "get_weather",
    }
