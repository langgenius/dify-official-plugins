"""Verify that streaming deltas containing both reasoning and content preserve the answer text."""

# isort: off
from models.llm.llm import GPUStackLanguageModel

import unittest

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


if __name__ == "__main__":
    unittest.main()
