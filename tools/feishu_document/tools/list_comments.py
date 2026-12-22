from collections.abc import Generator
from typing import Any

from dify_plugin import Tool
from dify_plugin.entities.tool import ToolInvokeMessage
from tools.feishu_api_utils import SignInAware, FeishuRequest


class ListCommentsTool(SignInAware, Tool):
    def _invoke(self, tool_parameters: dict[str, Any]) -> Generator[ToolInvokeMessage, None, None]:
        client = FeishuRequest.for_tool(self)
        p = tool_parameters
        status = p.get("status") or "all"
        solved = None if status == "all" else status == "solved"
        res = client.list_comments(p["document_id"], solved, p.get("page_size") or 50, p.get("page_token") or "")
        yield self.create_json_message(res)
