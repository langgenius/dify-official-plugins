import json
import unittest

from tools.bar import BarChartTool
from tools.line import LinearChartTool


class AxisChartTests(unittest.TestCase):
    def invoke(self, tool_class, axis, data):
        tool = tool_class.from_credentials({})
        messages = list(tool.invoke({"title": "Sales", "x_axis": axis, "data": data}))
        self.assertEqual(len(messages), 1)
        return messages[0].message.text

    def test_invalid_inputs_stop_after_one_prompt(self):
        mismatch = "Please provide one x-axis label for each data value"
        for tool in (BarChartTool, LinearChartTool):
            for axis, data, expected in [
                ("", "1", "Please input x_axis"),
                ("A", "", "Please input data"),
                ("A;B", "1", mismatch),
                ("A", "1;2", mismatch),
                ("A;B", "1;bad", "Please input valid numbers separated by ';'"),
                ("A", "NaN", "Please input valid numbers separated by ';'"),
                ("A", "1e999", "Please input valid numbers separated by ';'"),
            ]:
                with self.subTest(tool=tool.__name__, axis=axis, data=data):
                    self.assertEqual(self.invoke(tool, axis, data), expected)

    def test_valid_series_keep_labels_and_values_in_order(self):
        for tool, kind in [(BarChartTool, "bar"), (LinearChartTool, "line")]:
            with self.subTest(kind=kind):
                output = self.invoke(tool, "北;南;北", "1;-2.5;0")
                config = json.loads(
                    output.removeprefix("```echarts\n").removesuffix("\n```")
                )
                self.assertEqual(config["xAxis"]["data"], ["北", "南", "北"])
                self.assertEqual(config["series"][0]["type"], kind)
                self.assertEqual(config["series"][0]["data"], [1, -2.5, 0])
