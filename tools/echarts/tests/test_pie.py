import json
import unittest
from unittest.mock import MagicMock

from dify_plugin.entities.tool import ToolRuntime

from tools.pie import PieChartTool


class PieChartTests(unittest.TestCase):
    def invoke(self, categories, data):
        tool = PieChartTool(
            runtime=ToolRuntime(credentials={}, user_id=None, session_id=None),
            session=MagicMock(),
        )
        messages = list(
            tool.invoke({"title": "Sales", "categories": categories, "data": data})
        )
        self.assertEqual(len(messages), 1)
        return messages[0].message.text

    def test_mismatched_counts_do_not_produce_partial_charts(self):
        for categories, data in [("A;B", "1;2;3"), ("A;B;C", "1;2")]:
            with self.subTest(categories=categories, data=data):
                self.assertEqual(
                    self.invoke(categories, data),
                    "Please provide one category for each data value",
                )

    def test_missing_inputs_stop_after_one_prompt(self):
        self.assertEqual(self.invoke("", "1"), "Please input categories")
        self.assertEqual(self.invoke("A", ""), "Please input data")

    def test_matching_inputs_preserve_slice_order(self):
        output = self.invoke("北;南", "2.5;1")
        config = json.loads(output.removeprefix("```echarts\n").removesuffix("\n```"))
        self.assertEqual(
            config["series"][0]["data"],
            [{"name": "北", "value": 2.5}, {"name": "南", "value": 1.0}],
        )
