from collections.abc import Generator
from typing import Any

from dify_plugin import Tool
from dify_plugin.entities.tool import ToolInvokeMessage
from tools.approval_api import ApprovalClient
from tools.feishu_api_utils import SignInAware


class ListApprovalRequestsTool(SignInAware, Tool):
    def _invoke(self, tool_parameters: dict[str, Any]) -> Generator[ToolInvokeMessage, None, None]:
        client = ApprovalClient.for_tool(self)
        p = tool_parameters
        yield self.create_json_message(client.list_instances(p.get("approval_code") or "", p.get("start_time") or "", p.get("end_time") or "", p.get("page_size") or 20, p.get("page_token") or ""))
