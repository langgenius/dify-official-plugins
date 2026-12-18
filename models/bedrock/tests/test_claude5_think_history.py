"""Regression tests for Bedrock Claude Sonnet 5.5 empty <think> tags, history stripping, and inference-profile refusal detection (#4484)."""
import importlib
from unittest.mock import MagicMock, patch

import pytest

llm_mod = importlib.import_module("models.llm.llm")

from dify_plugin.entities.model.message import AssistantPromptMessage, UserPromptMessage

BedrockLLM = llm_mod.BedrockLargeLanguageModel


def _make_llm() -> BedrockLLM:
    llm = BedrockLLM.__new__(BedrockLLM)
    llm._calc_response_usage = MagicMock(return_value=None)
    return llm


class TestEmptyReasoningSuppression:
    def test_stream_omits_empty_think_tags_when_reasoning_text_is_empty(self):
        llm = _make_llm()
        events = [
            {"messageStart": {"role": "assistant"}},
            {"contentBlockDelta": {"contentBlockIndex": 0, "delta": {"reasoningContent": {"text": ""}}}},
            {"contentBlockDelta": {"contentBlockIndex": 0, "delta": {"reasoningContent": {"signature": "sig123"}}}},
            {"contentBlockStop": {"contentBlockIndex": 0}},
            {"contentBlockDelta": {"contentBlockIndex": 1, "delta": {"text": "Hello! How can I help?"}}},
            {"contentBlockStop": {"contentBlockIndex": 1}},
            {"messageStop": {"stopReason": "end_turn"}},
            {"metadata": {"usage": {"inputTokens": 10, "outputTokens": 5}}},
        ]
        chunks = list(
            llm._handle_converse_stream_response(
                "global.anthropic.claude-sonnet-5-5",
                {},
                {"stream": iter(events)},
                [UserPromptMessage(content="Hi")],
            )
        )
        combined = "".join(c.delta.message.content for c in chunks)
        assert combined == "Hello! How can I help?"
        assert "<think>" not in combined
        assert "</think>" not in combined

    def test_stream_preserves_non_empty_reasoning_tags(self):
        llm = _make_llm()
        events = [
            {"messageStart": {"role": "assistant"}},
            {"contentBlockDelta": {"contentBlockIndex": 0, "delta": {"reasoningContent": {"text": ""}}}},
            {"contentBlockDelta": {"contentBlockIndex": 0, "delta": {"reasoningContent": {"text": "Thinking..."}}}},
            {"contentBlockStop": {"contentBlockIndex": 0}},
            {"contentBlockDelta": {"contentBlockIndex": 1, "delta": {"text": "Answer."}}},
            {"contentBlockStop": {"contentBlockIndex": 1}},
            {"messageStop": {"stopReason": "end_turn"}},
            {"metadata": {"usage": {"inputTokens": 10, "outputTokens": 5}}},
        ]
        chunks = list(
            llm._handle_converse_stream_response(
                "global.anthropic.claude-sonnet-5-5",
                {},
                {"stream": iter(events)},
                [UserPromptMessage(content="Hi")],
            )
        )
        combined = "".join(c.delta.message.content for c in chunks)
        assert combined == "<think>\nThinking...\n</think>Answer."

    def test_non_streaming_fold_ignores_empty_reasoning_text(self):
        content = [
            {"reasoningContent": {"reasoningText": {"text": "", "signature": "sig123"}}},
            {"text": "Hello!"},
        ]
        filtered, prefix = BedrockLLM._fold_reasoning_content(content)
        assert filtered == [{"text": "Hello!"}]
        assert prefix == ""

    def test_non_streaming_fold_keeps_non_empty_reasoning_text(self):
        content = [
            {"reasoningContent": {"reasoningText": {"text": "Step 1"}}},
            {"text": "Hello!"},
        ]
        filtered, prefix = BedrockLLM._fold_reasoning_content(content)
        assert filtered == [{"text": "Hello!"}]
        assert prefix == "<think>\nStep 1\n</think>\n"


class TestStripThinkTagsInHistory:
    def test_strips_empty_and_non_empty_think_tags_from_assistant_history(self):
        llm = _make_llm()
        empty_tag = llm._convert_prompt_message_to_dict(
            AssistantPromptMessage(content="<think>\n\n</think>Hello! How can I help you today?")
        )
        assert empty_tag == {"role": "assistant", "content": [{"text": "Hello! How can I help you today?"}]}

        summarized_tag = llm._convert_prompt_message_to_dict(
            AssistantPromptMessage(content="<think>\nThe user greeted me.\n</think>\nHello!")
        )
        assert summarized_tag == {"role": "assistant", "content": [{"text": "Hello!"}]}

    def test_preserves_think_tags_in_user_messages(self):
        llm = _make_llm()
        user_msg = llm._convert_prompt_message_to_dict(
            UserPromptMessage(content="Why does <think>foo</think> appear?")
        )
        assert user_msg == {"role": "user", "content": [{"text": "Why does <think>foo</think> appear?"}]}


class TestInferenceProfileClaude5RefusalDetection:
    def test_custom_inference_profile_arn_raises_on_content_filtered(self):
        llm = _make_llm()
        fake_client = MagicMock()
        fake_client.converse_stream.return_value = {
            "stream": iter([
                {"messageStop": {"stopReason": "content_filtered"}},
                {"metadata": {"usage": {"inputTokens": 10, "outputTokens": 0}}},
            ])
        }
        model_info = {
            "model": "arn:aws:bedrock:us-east-1:123456789012:application-inference-profile/sonnet55",
            "underlying_model_id": "global.anthropic.claude-sonnet-5-5",
            "support_system_prompts": True,
            "support_tool_use": True,
        }
        with patch.object(llm_mod, "get_bedrock_client", return_value=fake_client):
            gen = llm._generate_with_converse(
                model_info=model_info,
                credentials={},
                prompt_messages=[UserPromptMessage(content="Hi")],
                model_parameters={},
                stop=None,
                stream=True,
                user=None,
            )
            with pytest.raises(llm_mod.InvokeError, match="refus"):
                list(gen)
        # Custom ARN does not attempt an invalid fallback call.
        assert fake_client.converse_stream.call_count == 1
