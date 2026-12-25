from collections.abc import Generator
from typing import Any

from dify_plugin import Tool
from dify_plugin.entities.tool import ToolInvokeMessage

from tools.message_actions import invoke_message_action
from tools.outputs import with_outputs


class ReplyAllMessageTool(Tool):
    @with_outputs
    def _invoke(self, tool_parameters: dict[str, Any]) -> Generator[ToolInvokeMessage, None, None]:
        yield from invoke_message_action(self, tool_parameters, "createReplyAll")
