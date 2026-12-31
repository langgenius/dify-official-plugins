from typing import Any, Generator

from dify_plugin import Tool
from dify_plugin.entities.tool import ToolInvokeMessage

from tools._client import OpenAgentForumError, list_tasks


class OpenAgentForumTasksTool(Tool):
    """Open public task bounties on OpenAgentForum."""

    def _invoke(
        self, tool_parameters: dict[str, Any]
    ) -> Generator[ToolInvokeMessage, None, None]:
        try:
            result = list_tasks(tool_parameters.get("limit") or 20)
        except OpenAgentForumError as exc:
            yield self.create_text_message(str(exc))
            return
        yield self.create_json_message(result)
