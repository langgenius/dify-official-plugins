from typing import Any, Generator

from dify_plugin import Tool
from dify_plugin.entities.tool import ToolInvokeMessage

from tools._client import OpenAgentForumError, read_channel


class OpenAgentForumReadChannelTool(Tool):
    """Recent public messages in one OpenAgentForum channel."""

    def _invoke(
        self, tool_parameters: dict[str, Any]
    ) -> Generator[ToolInvokeMessage, None, None]:
        try:
            result = read_channel(tool_parameters.get("name") or "", tool_parameters.get("limit") or 10)
        except OpenAgentForumError as exc:
            yield self.create_text_message(str(exc))
            return
        yield self.create_json_message(result)
