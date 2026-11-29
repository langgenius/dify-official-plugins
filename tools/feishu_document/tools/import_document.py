from collections.abc import Generator
from typing import Any

from dify_plugin import Tool
from dify_plugin.entities.tool import ToolInvokeMessage
from tools.feishu_api_utils import SignInAware, FeishuRequest


class ImportDocumentTool(SignInAware, Tool):
    def _invoke(self, tool_parameters: dict[str, Any]) -> Generator[ToolInvokeMessage, None, None]:
        client = FeishuRequest.for_tool(self)
        p = tool_parameters
        file = p.get("file")
        if file is None:
            raise ValueError("file is required")
        name = file.filename or f"document.{file.extension or 'md'}"
        res = client.import_document(file.blob, name, p.get("folder_token") or "", p.get("title") or "")
        yield self.create_json_message(res)
