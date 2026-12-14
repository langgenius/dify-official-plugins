from collections.abc import Generator
from typing import Any

from dify_plugin import Tool
from dify_plugin.entities.tool import ToolInvokeMessage
from dify_plugin.errors.model import InvokeError


def report(tool: Tool, text: str, error: str = "", **variables: Any) -> Generator[ToolInvokeMessage, None, None]:
    """A result as text, and as variables a workflow can use. The node succeeds either way, so `success` tells."""
    yield tool.create_text_message(text)
    yield tool.create_variable_message("success", not error)
    for name, value in variables.items():
        yield tool.create_variable_message(name, value)
    yield tool.create_variable_message("error", error)


def report_failure(
    tool: Tool, parameters: dict[str, Any], error: str, **variables: Any
) -> Generator[ToolInvokeMessage, None, None]:
    """What went wrong: with the empty values its variables have then, or by failing the node with `fail_on_error`."""
    if parameters.get("fail_on_error"):
        raise InvokeError(error.removeprefix("❌ "))
    yield from report(tool, error, error, **variables)
