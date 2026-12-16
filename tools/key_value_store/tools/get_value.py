from collections.abc import Generator
from typing import Any

from dify_plugin import Tool
from dify_plugin.entities.tool import ToolInvokeMessage

from tools.store import Store


class GetValueTool(Tool):
    def _invoke(self, tool_parameters: dict[str, Any]) -> Generator[ToolInvokeMessage, None, None]:
        """Get the value stored under a key"""
        value = Store(self, tool_parameters).get()
        yield self.create_text_message(value if value is not None else "Nothing is stored under this key")
        yield self.create_variable_message("found", value is not None)
        yield self.create_variable_message("value", value or "")
