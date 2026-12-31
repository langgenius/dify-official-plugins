import unittest
from unittest.mock import MagicMock, patch

import matplotlib

matplotlib.use("Agg")

import matplotlib.pyplot as plt
from dify_plugin.entities.tool import ToolRuntime
from tools.bar import BarChartTool
from tools.line import LinearChartTool
from tools.pie import PieChartTool


class ChartInputTests(unittest.TestCase):
    tool_classes = (BarChartTool, LinearChartTool, PieChartTool)

    def invoke(self, tool_class, parameters):
        tool = tool_class(
            runtime=ToolRuntime(credentials={}, user_id=None, session_id=None),
            session=MagicMock(),
        )
        return list(tool._invoke(parameters))

    def test_missing_and_empty_data_stop_after_one_prompt(self):
        for tool_class in self.tool_classes:
            for parameters in ({}, {"data": ""}, {"data": "   "}):
                with self.subTest(tool=tool_class.__name__, parameters=parameters):
                    with patch("matplotlib.pyplot.subplots") as subplots:
                        messages = self.invoke(tool_class, parameters)
                    self.assertEqual(len(messages), 1)
                    self.assertEqual(messages[0].message.text, "Please input data")
                    subplots.assert_not_called()

    def test_invalid_values_return_one_error_without_drawing(self):
        for tool_class in self.tool_classes:
            for data in ("1;;3", "1; ;3", "1;bad;3", ";"):
                with self.subTest(tool=tool_class.__name__, data=data):
                    with patch("matplotlib.pyplot.subplots") as subplots:
                        messages = self.invoke(tool_class, {"data": data})
                    self.assertEqual(len(messages), 1)
                    self.assertEqual(
                        messages[0].message.text,
                        "Please input valid numbers separated by ';'",
                    )
                    subplots.assert_not_called()

    def test_invalid_pie_values_stop_before_drawing(self):
        for data in ("-1;2", "0;0", "NaN;1", "1;inf", "1e999;2"):
            with self.subTest(data=data):
                with patch("matplotlib.pyplot.subplots") as subplots:
                    messages = self.invoke(PieChartTool, {"data": data})
                subplots.assert_not_called()
                self.assertEqual(len(messages), 1)
                self.assertIn("at least one positive value", messages[0].message.text)

    def test_pie_accepts_zero_alongside_positive_values(self):
        fig, ax = plt.subplots()
        self.addCleanup(plt.close, fig)
        with patch("matplotlib.pyplot.subplots", return_value=(fig, ax)):
            messages = self.invoke(PieChartTool, {"data": "0;1;3"})
        self.assertEqual(messages[-1].meta["mime_type"], "image/png")
        self.assertFalse(plt.fignum_exists(fig.number))
        self.assertEqual(len(ax.patches), 3)
        for wedge, angle in zip(ax.patches, (0, 90, 270)):
            self.assertAlmostEqual(wedge.theta2 - wedge.theta1, angle, places=4)

    def test_line_keeps_separate_positions_for_repeated_labels(self):
        for axis, labels in (
            ("Mon;Tue;Mon", ["Mon", "Tue", "Mon"]),
            (
                "2026-12-23 09:00;2026-12-23 10:00;2026-12-23 11:00",
                ["2026-12-23..."] * 3,
            ),
        ):
            with self.subTest(axis=axis):
                fig, ax = plt.subplots()
                with patch("matplotlib.pyplot.subplots", return_value=(fig, ax)):
                    self.invoke(LinearChartTool, {"data": "10;30;20", "x_axis": axis})

                self.assertEqual(ax.lines[0].get_xdata(orig=False).tolist(), [0, 1, 2])
                self.assertEqual(ax.get_xticks().tolist(), [0, 1, 2])
                self.assertEqual([t.get_text() for t in ax.get_xticklabels()], labels)

    def test_valid_data_and_trailing_separator_generate_png(self):
        for tool_class in self.tool_classes:
            for data in ("1;2", "1.5;2.5", "1;2;", "1;2; "):
                with self.subTest(tool=tool_class.__name__, data=data):
                    messages = self.invoke(
                        tool_class,
                        {"data": data, "x_axis": "a;b", "categories": "a;b"},
                    )
                    self.assertEqual(len(messages), 2)
                    self.assertEqual(
                        messages[-1].message.blob[:8], b"\x89PNG\r\n\x1a\n"
                    )
                    self.assertEqual(messages[-1].meta["mime_type"], "image/png")
                    self.assertEqual(plt.get_fignums(), [])


if __name__ == "__main__":
    unittest.main()
