"""Verify reasoning blocks, final answers and metadata from GPUStack chat responses."""

# isort: off
from dify_plugin.entities.model.message import UserPromptMessage
from models.llm.llm import GPUStackLanguageModel

import unittest
from unittest.mock import Mock, patch

# isort: on


class ReasoningTests(unittest.TestCase):
    def setUp(self):
        self.model = GPUStackLanguageModel(model_schemas=[])

    def test_reasoning_and_content_in_same_delta(self):
        output, is_reasoning = self.model._wrap_thinking_by_reasoning_content(
            {"reasoning": "thinking", "content": "{"},
            True,
        )

        self.assertEqual(output, "thinking\n</think>{")
        self.assertFalse(is_reasoning)

    def test_reasoning_and_content_in_first_delta(self):
        output, is_reasoning = self.model._wrap_thinking_by_reasoning_content(
            {"reasoning": "thinking", "content": "{"},
            False,
        )

        self.assertEqual(output, "<think>\nthinking\n</think>{")
        self.assertFalse(is_reasoning)


class NonStreamingReasoningTests(unittest.TestCase):
    def setUp(self):
        self.model = GPUStackLanguageModel(model_schemas=[])

    def invoke(self, message, thinking=None, mode="chat"):
        credentials = {
            "mode": mode,
            "context_size": "8192",
            "endpoint_url": "http://gpustack.test/v1",
            "agent_thought_support": "supported",
            "compatibility_mode": "strict",
            "function_calling_type": "tool_call",
        }
        parameters = {"reasoning_effort": "low"}
        if thinking is not None:
            parameters["enable_thinking"] = thinking
        choice = {"message": message} if mode == "chat" else {"text": message["content"]}
        response = Mock(status_code=200, encoding="utf-8")
        response.json.return_value = {
            "id": "resp-123",
            "choices": [choice],
            "usage": {"prompt_tokens": 2, "completion_tokens": 4, "total_tokens": 6},
        }
        with patch("requests.post", return_value=response):
            (chunk,) = self.model.invoke(
                "test", credentials, [UserPromptMessage(content="Review")], parameters, stream=False
            )
        return chunk.delta

    def test_disabled_thinking_returns_only_the_final_answer(self):
        for answer in ("A", '{"grade":"A"}', "    indented answer"):
            with self.subTest(answer=answer):
                result = self.invoke({"content": f"sample\n</think>\n\n{answer}"}, thinking=False)
                self.assertEqual(result.message.content, answer)

    def test_prefilled_reasoning_is_marked_when_enabled_or_left_to_backend(self):
        original = "sample\n</think>\n\nA"
        for thinking in (True, None):
            with self.subTest(thinking=thinking):
                result = self.invoke({"content": original}, thinking=thinking)
                self.assertEqual(result.message.content, "<think>\n" + original)

    def test_literal_closing_tags_in_answers_are_preserved(self):
        examples = (
            'Return the text "</think>" literally.',
            '{"marker": "</think>"}',
            "Example:\n```xml\n</think>\n```\nDone",
            "Example:\n~~~~xml\n</think>\n~~~\n</think>\n~~~~\nDone",
            "Example:\n```xml\n<think>\n</think>\n```\nDone",
            "Example:\n<think>\nsample\n</think>\nDone",
        )
        for content in examples:
            with self.subTest(content=content):
                result = self.invoke({"content": content}, thinking=False)
                self.assertEqual(result.message.content, content)

    def test_quoted_tag_in_reasoning_does_not_end_the_block(self):
        content = "sample mentioning `<think>`\n```xml\n</think>\n```\nmore\n</think>\n\nA"
        for opening in ("", "<think>\n"):
            with self.subTest(opening=opening):
                result = self.invoke({"content": opening + content}, thinking=False)
                self.assertEqual(result.message.content, "A")

    def test_indented_code_with_a_closing_tag_preserves_the_entire_answer(self):
        for indent in ("    ", "\t"):
            content = f"Example:\n\n{indent}</think>\n\nEnd of example."
            for thinking in (True, False, None):
                with self.subTest(indent=indent, thinking=thinking):
                    result = self.invoke({"content": content}, thinking=thinking)
                    self.assertEqual(result.message.content, content)

    def test_disabled_thinking_hides_a_block_without_a_reliable_end(self):
        for content in ("<think>unfinished", "<think>\nsample\n```xml\n</think>\n\nmore"):
            with self.subTest(content=content):
                result = self.invoke({"content": content}, thinking=False)
                self.assertEqual(result.message.content, "")

    def test_inline_code_in_an_explicit_thinking_block_preserves_the_answer_boundary(self):
        content = "<think>Use the `</think>` delimiter.\nmore\n</think>\n\nA"
        result = self.invoke({"content": content}, thinking=False)
        self.assertEqual(result.message.content, "A")

    def test_separate_reasoning_fields_are_wrapped_once(self):
        for field in ("reasoning", "reasoning_content"):
            for content in ("A", None):
                with self.subTest(field=field, content=content):
                    result = self.invoke({"content": content, field: "sample"}, thinking=True)
                    self.assertEqual(result.message.content, "<think>\nsample\n</think>" + (content or ""))
        wrapped = "<think>\nsample\n</think>A"
        result = self.invoke({"content": wrapped, "reasoning": "sample"}, thinking=True)
        self.assertEqual(result.message.content, wrapped)

    def test_separate_reasoning_uses_primary_field_then_legacy_fallback(self):
        message = {"content": "A", "reasoning": "primary", "reasoning_content": "legacy"}
        result = self.invoke(message, thinking=True)
        self.assertEqual(result.message.content, "<think>\nprimary\n</think>A")
        result = self.invoke({**message, "reasoning": ""}, thinking=True)
        self.assertEqual(result.message.content, "<think>\nlegacy\n</think>A")

    def test_disabled_thinking_preserves_explicit_answer_boundary(self):
        for answer in ('{"grade":"A"}', "A literal marker follows:\n</think>\nEnd of example."):
            with self.subTest(answer=answer):
                message = {"reasoning": "sample\n</think>\nmore", "content": answer}
                self.assertEqual(self.invoke(message, thinking=False).message.content, answer)

    def test_disabled_thinking_keeps_tool_call_and_usage(self):
        call = {"id": "call-1", "type": "function", "function": {"name": "lookup", "arguments": "{}"}}
        message = {"content": None, "reasoning_content": "sample", "tool_calls": [call]}
        result = self.invoke(message, thinking=False)
        self.assertEqual(result.message.content, "")
        (tool_call,) = result.message.tool_calls
        self.assertEqual(tool_call.id, "call-1")
        self.assertEqual((tool_call.function.name, tool_call.function.arguments), ("lookup", "{}"))
        self.assertEqual((result.usage.prompt_tokens, result.usage.completion_tokens), (2, 4))

    def test_completion_text_keeps_standalone_closing_tag(self):
        content = "literal\n</think>\n\nA"
        result = self.invoke({"content": content}, thinking=False, mode="completion")
        self.assertEqual(result.message.content, content)


if __name__ == "__main__":
    unittest.main()
