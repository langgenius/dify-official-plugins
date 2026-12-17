from collections.abc import Generator
from typing import Any

from dify_plugin import Tool
from dify_plugin.entities.tool import ToolInvokeMessage
from tools.feishu_api_utils import SignInAware, FeishuRequest


class ExportDocumentTool(SignInAware, Tool):
    def _invoke(self, tool_parameters: dict[str, Any]) -> Generator[ToolInvokeMessage, None, None]:
        client = FeishuRequest.for_tool(self)
        p = tool_parameters
        content, name, mime = client.export_document(p["document_id"], p.get("file_extension") or "docx")
        yield self.create_blob_message(content, meta={"mime_type": mime, "filename": name})
        yield self.create_text_message(f"Exported {name}.")
