from collections.abc import Generator
from typing import Any

from dify_plugin import Tool
from dify_plugin.entities.tool import ToolInvokeMessage
from tools.approval_api import ApprovalClient
from tools.feishu_api_utils import SignInAware


class CreateApprovalTool(SignInAware, Tool):
    def _invoke(self, tool_parameters: dict[str, Any]) -> Generator[ToolInvokeMessage, None, None]:
        client = ApprovalClient.for_tool(self)
        p = tool_parameters
        yield self.create_json_message(client.create_instance(p["approval_code"], p.get("form") or "[]", p.get("user") or "", p.get("title") or ""))
