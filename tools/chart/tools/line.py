import io
from typing import Any, Generator
import matplotlib.pyplot as plt
from dify_plugin.entities.tool import ToolInvokeMessage
from dify_plugin import Tool


class LinearChartTool(Tool):
    def _invoke(
        self, tool_parameters: dict[str, Any]
    ) -> Generator[ToolInvokeMessage, None, None]:
        data = tool_parameters.get("data", "")
        if not data or not data.strip():
            yield self.create_text_message("Please input data")
            return
        data = data.strip().rstrip(";").split(";")
        axis = tool_parameters.get("x_axis") or None
        if axis:
            axis = axis.split(";")
            if len(axis) != len(data):
                axis = None
        try:
            if all((i.isdigit() for i in data)):
                data = [int(i) for i in data]
            else:
                data = [float(i) for i in data]
        except ValueError:
            yield self.create_text_message("Please input valid numbers separated by ';'")
            return
        (flg, ax) = plt.subplots(figsize=(10, 8))
        # Plot by position so repeated labels cannot collapse distinct points.
        ax.plot(data)
        if axis:
            axis = [label[:10] + "..." if len(label) > 10 else label for label in axis]
            ax.set_xticks(range(len(data)), labels=axis, rotation=45, ha="right")
        buf = io.BytesIO()
        flg.savefig(buf, format="png")
        buf.seek(0)
        plt.close(flg)
        yield self.create_text_message("the linear chart is saved as an image.")
        yield self.create_blob_message(blob=buf.read(), meta={"mime_type": "image/png"})
