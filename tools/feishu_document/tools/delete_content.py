from collections.abc import Generator
from typing import Any

from dify_plugin import Tool
from dify_plugin.entities.tool import ToolInvokeMessage
from tools.feishu_api_utils import SignInAware, FeishuRequest


class DeleteContentTool(SignInAware, Tool):
    def _invoke(self, tool_parameters: dict[str, Any]) -> Generator[ToolInvokeMessage, None, None]:
        client = FeishuRequest.for_tool(self)
        p = tool_parameters
        res = client.delete_content(p["document_id"], p.get("heading") or "", p.get("block_ids") or "")
        yield self.create_json_message(res)
