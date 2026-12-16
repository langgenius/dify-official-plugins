from collections.abc import Generator
from typing import Any

from dify_plugin import Tool
from dify_plugin.entities.tool import ToolInvokeMessage

from tools.store import Store


class DeleteValueTool(Tool):
    def _invoke(self, tool_parameters: dict[str, Any]) -> Generator[ToolInvokeMessage, None, None]:
        """Forget a key"""
        deleted = Store(self, tool_parameters).delete()
        yield self.create_text_message("Deleted" if deleted else "Nothing is stored under this key")
        yield self.create_variable_message("deleted", deleted)
