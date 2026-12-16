from collections.abc import Generator
from typing import Any

from dify_plugin import Tool
from dify_plugin.entities.tool import ToolInvokeMessage

from tools.store import Store


class SetValueTool(Tool):
    def _invoke(self, tool_parameters: dict[str, Any]) -> Generator[ToolInvokeMessage, None, None]:
        """Store a value under a key, and tell what was there before"""
        store = Store(self, tool_parameters)
        value = str(tool_parameters.get("value") or "")
        previous = store.get()
        written = previous is None or not tool_parameters.get("only_if_absent")
        if written:
            store.set(value)
        yield self.create_text_message("Stored" if written else "Not stored: the key already has a value")
        yield self.create_variable_message("written", written)
        yield self.create_variable_message("found", previous is not None)
        yield self.create_variable_message("previous", previous or "")
