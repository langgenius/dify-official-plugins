import json
from typing import Any, Generator

from dify_plugin import Tool
from dify_plugin.entities.tool import ToolInvokeMessage

from tools.axis_data import parse_axis_data


class LinearChartTool(Tool):
    def _invoke(
            self, tool_parameters: dict[str, Any]
    ) -> Generator[ToolInvokeMessage, None, None]:
        title = tool_parameters.get("title", "")

        try:
            axis, data = parse_axis_data(
                tool_parameters.get("x_axis", ""), tool_parameters.get("data", "")
            )
        except ValueError as exc:
            yield self.create_text_message(str(exc))
            return

        echarts_config = {
            "title": {
                "left": 'center',
                "text": title
            },
            "tooltip": {
                "trigger": 'axis',
                "axisPointer": {
                    "type": 'cross'
                }
            },
            "xAxis": {
                "type": 'category',
                "data": axis
            },
            "yAxis": {
                "type": 'value'
            },
            "series": [
                {
                    "data": data,
                    "type": 'line',
                    "smooth": True
                }
            ]
        }

        output = f"```echarts\n{json.dumps(echarts_config, indent=2, ensure_ascii=False)}\n```"

        yield self.create_text_message(output)
