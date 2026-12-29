from collections.abc import Generator
from typing import Any

from dify_plugin import Tool
from dify_plugin.entities.tool import ToolInvokeMessage


def messages(
    tool: Tool, payload: dict[str, Any], text: str
) -> Generator[ToolInvokeMessage, None, None]:
    yield tool.create_json_message(payload)
    for name, value in payload.items():
        yield tool.create_variable_message(name, value)
    yield tool.create_text_message(text)
