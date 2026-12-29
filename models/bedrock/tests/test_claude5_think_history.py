"""Regressions for Bedrock Converse reasoning and history replay (#4484)."""

from unittest.mock import Mock, patch

import pytest
from dify_plugin.entities.model.llm import LLMUsage
from dify_plugin.entities.model.message import (
    AssistantPromptMessage,
    SystemPromptMessage,
    TextPromptMessageContent,
    ToolPromptMessage,
    UserPromptMessage,
)
from dify_plugin.errors.model import InvokeError

from models.llm.llm import BedrockLargeLanguageModel

SONNET = "global.anthropic.claude-sonnet-5-5"
PROFILE = "arn:aws:bedrock:us-east-1:123456789012:application-inference-profile/test"
META = {"metadata": {"usage": {"inputTokens": 10, "outputTokens": 5}}}


@pytest.fixture
def llm():
    model = BedrockLargeLanguageModel([])
    model._calc_response_usage = Mock(return_value=LLMUsage.empty_usage())
    return model


def stream_reply(llm, blocks, answer):
    events = [{"messageStart": {"role": "assistant"}}]
    for index, parts in enumerate(blocks):
        for part in [*parts, {"signature": "sig"}]:
            events.append(
                {
                    "contentBlockDelta": {
                        "contentBlockIndex": index,
                        "delta": {"reasoningContent": part},
                    }
                }
            )
        events.append({"contentBlockStop": {"contentBlockIndex": index}})
    events.extend(
        [
            {"contentBlockDelta": {"contentBlockIndex": len(blocks), "delta": {"text": answer}}},
            {"contentBlockStop": {"contentBlockIndex": len(blocks)}},
            {"messageStop": {"stopReason": "end_turn"}},
            META,
        ]
    )
    chunks = list(llm._handle_converse_stream_response(SONNET, {}, {"stream": events}, []))
    assert chunks[-1].delta.finish_reason == "end_turn"
    llm._calc_response_usage.assert_called_once_with(SONNET, {}, 10, 5)
    return [c.delta.message.content for c in chunks[:-1]]


@pytest.mark.parametrize("block", [[], [{"text": ""}], [{"text": " "}]])
def test_omitted_reasoning_emits_only_the_answer(llm, block):
    answer = '{"answer": "ok"}'
    assert stream_reply(llm, [block], answer) == [answer]


def test_literal_think_text_does_not_trigger_a_closing_tag(llm):
    literal = "<think>example</think>"
    assert stream_reply(llm, [[{"text": ""}]], literal) == [literal]


def test_each_visible_reasoning_block_is_balanced(llm):
    blocks = [
        [{"text": ""}, {"text": "First"}, {"text": " "}, {"text": "step"}],
        [{"text": "Next"}],
    ]
    assert "".join(stream_reply(llm, blocks, "Answer")) == (
        "<think>\nFirst step\n</think><think>\nNext\n</think>Answer"
    )


@pytest.mark.parametrize("text", ["", " ", "Summary"])
def test_non_streaming_reasoning(llm, text):
    answer = {"text": "Hello!"}
    content = [{"reasoningContent": {"reasoningText": {"text": text, "signature": "sig"}}}, answer]
    filtered, prefix = llm._fold_reasoning_content(content)
    assert filtered == [answer]
    assert prefix == ("<think>\nSummary\n</think>\n" if text == "Summary" else "")


@pytest.mark.parametrize(
    ("history", "expected"),
    [
        ("<think>\n\n</think>Hello!", "Hello!"),
        ("<think>\nSummary\n</think>\n    return 1", "    return 1"),
        (
            '<think>\nA\n</think><think>\nB\n</think>{"tag":"<think>x</think>"}',
            '{"tag":"<think>x</think>"}',
        ),
        ("<think>example</think>", "<think>example</think>"),
        ("<think>\nstill writing", "<think>\nstill writing"),
        ("<think>\nSummary\n</think>   ", None),
        (
            [
                TextPromptMessageContent(data="<think>\nA\n</think>"),
                TextPromptMessageContent(data="Hello!"),
            ],
            "Hello!",
        ),
    ],
)
def test_only_remove_folded_assistant_prefixes_from_replay(llm, history, expected):
    literal = "Explain <think>code</think>"
    prompts = [
        SystemPromptMessage(content=f"  {literal}  "),
        UserPromptMessage(content=literal),
        AssistantPromptMessage(content=history),
        UserPromptMessage(content="next"),
    ]
    original = [p.model_copy(deep=True) for p in prompts]
    system, messages = llm._convert_converse_prompt_messages(
        prompts, SONNET, system_cache_checkpoint=False
    )
    assert system == [{"text": literal}]
    assert messages[0] == {"role": "user", "content": [{"text": literal}]}
    assert messages[-1] == {"role": "user", "content": [{"text": "next"}]}
    if expected is None:
        assert len(messages) == 2
    else:
        assert messages[1] == {"role": "assistant", "content": [{"text": expected}]}
    assert prompts == original


def test_other_models_keep_assistant_history(llm):
    content = "<think>\nExample\n</think>Text"
    _, messages = llm._convert_converse_prompt_messages(
        [AssistantPromptMessage(content=content)], "amazon.nova-pro-v1:0"
    )
    assert messages[0]["content"] == [{"text": content}]


def test_tool_history_survives_reasoning_cleanup(llm):
    literal = "<think>\nExample\n</think>"
    call = AssistantPromptMessage.ToolCall(
        id="abc",
        type="function",
        function=AssistantPromptMessage.ToolCall.ToolCallFunction(
            name="lookup", arguments='{"text":"<think>x</think>"}'
        ),
    )
    _, messages = llm._convert_converse_prompt_messages(
        [
            AssistantPromptMessage(content=literal, tool_calls=[call]),
            ToolPromptMessage(content=literal, tool_call_id="abc"),
        ],
        SONNET,
    )
    assert messages[0]["content"][0]["toolUse"]["input"]["text"] == "<think>x</think>"
    assert messages[1]["content"][0]["toolResult"]["content"] == [{"json": {"text": literal}}]


@pytest.mark.parametrize("stream,metadata", [(False, []), (True, [META]), (True, [])])
def test_custom_profile_refusal_reports_error_without_changing_model(llm, stream, metadata):
    client = Mock()
    stop = {"stopReason": "content_filtered"}
    client.converse.return_value = stop
    client.converse_stream.return_value = {"stream": [{"messageStop": stop}, *metadata]}
    info = {
        "model": PROFILE,
        "underlying_model_id": SONNET,
        "support_system_prompts": True,
        "support_tool_use": True,
    }
    with (
        patch("models.llm.llm.get_bedrock_client", return_value=client),
        pytest.raises(InvokeError, match="refus") as error,
    ):
        result = llm._generate_with_converse(
            info, {}, [UserPromptMessage(content="Hi")], {}, stream=stream
        )
        if stream:
            list(result)
    send = client.converse_stream if stream else client.converse
    send.assert_called_once()
    assert send.call_args.kwargs["modelId"] == PROFILE
    assert "additionalModelResponseFieldPaths" not in send.call_args.kwargs
    assert PROFILE not in str(error.value)
    assert "content_filtered" in str(error.value)
    assert "fallback" not in str(error.value).lower()


def test_empty_reasoning_before_refusal_does_not_switch_models(llm):
    client = Mock()
    client.converse_stream.return_value = {
        "stream": [
            {
                "contentBlockDelta": {
                    "contentBlockIndex": 0,
                    "delta": {"reasoningContent": {"text": ""}},
                }
            },
            {"contentBlockStop": {"contentBlockIndex": 0}},
            {"messageStop": {"stopReason": "content_filtered"}},
            META,
        ]
    }
    info = {"model": SONNET, "support_system_prompts": True, "support_tool_use": True}
    with (
        patch("models.llm.llm.get_bedrock_client", return_value=client),
        pytest.raises(InvokeError, match="refus"),
    ):
        list(
            llm._generate_with_converse(
                info, {}, [UserPromptMessage(content="Hi")], {}, stream=True
            )
        )
    client.converse_stream.assert_called_once()
