from collections.abc import Generator
from typing import Any

from dify_plugin import Tool
from dify_plugin.entities.tool import ToolInvokeMessage
from tools.feishu_api_utils import SignInAware, FeishuRequest


class AddCommentTool(SignInAware, Tool):
    def _invoke(self, tool_parameters: dict[str, Any]) -> Generator[ToolInvokeMessage, None, None]:
        client = FeishuRequest.for_tool(self)
        p = tool_parameters
        yield self.create_json_message(client.add_comment(p["document_id"], p.get("content") or ""))
