from collections.abc import Generator
from typing import Any

from dify_plugin import Tool
from dify_plugin.entities.tool import ToolInvokeMessage
from tools.feishu_api_utils import SignInAware, FeishuRequest


class SearchDocumentsTool(SignInAware, Tool):
    def _invoke(self, tool_parameters: dict[str, Any]) -> Generator[ToolInvokeMessage, None, None]:
        client = FeishuRequest.for_tool(self)
        p = tool_parameters
        res = client.search_documents(p.get("query", ""), p.get("doc_types") or "", p.get("page_size") or 20, p.get("page_token") or "")
        yield self.create_json_message(res)
