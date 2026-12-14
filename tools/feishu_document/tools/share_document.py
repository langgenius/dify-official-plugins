from collections.abc import Generator
from typing import Any

from dify_plugin import Tool
from dify_plugin.entities.tool import ToolInvokeMessage
from tools.feishu_api_utils import SignInAware, FeishuRequest


class ShareDocumentTool(SignInAware, Tool):
    def _invoke(self, tool_parameters: dict[str, Any]) -> Generator[ToolInvokeMessage, None, None]:
        client = FeishuRequest.for_tool(self)
        p = tool_parameters
        res = client.share_document(p["document_id"], p.get("member") or "", p.get("perm") or "view", p.get("need_notification", True) is not False)
        yield self.create_json_message(res)
