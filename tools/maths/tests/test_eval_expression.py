import unittest
from unittest.mock import MagicMock, patch

from dify_plugin.entities.tool import ToolRuntime

from tools.eval_expression import EvaluateExpressionTool


class EvaluateExpressionTests(unittest.TestCase):
    def setUp(self):
        self.tool = EvaluateExpressionTool(
            runtime=ToolRuntime(credentials={}, user_id=None, session_id=None),
            session=MagicMock(),
        )

    def test_blank_expression_returns_one_error_without_evaluation(self):
        for params in ({}, {"expression": ""}, {"expression": "  \t\n"}):
            with (
                self.subTest(params=params),
                patch("tools.eval_expression.ne.evaluate") as evaluate,
            ):
                messages = list(self.tool.invoke(params))
                self.assertEqual(
                    [m.message.text for m in messages], ["Invalid expression"]
                )
                evaluate.assert_not_called()

    def test_valid_expression_is_trimmed_and_evaluated(self):
        messages = list(self.tool.invoke({"expression": " 2+3 "}))
        self.assertEqual(
            [m.message.text for m in messages],
            ['The result of the expression "2+3" is 5'],
        )
