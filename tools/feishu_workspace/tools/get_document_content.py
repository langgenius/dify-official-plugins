from dify_plugin import Tool
from tools.common import FeishuTool
from tools.docs import resolve_docx
from tools.feishu_client import feishu_request, require, segment


class GetDocumentContentTool(FeishuTool, Tool):
    def run(self, ctx, p):
        (document,) = require(p, "document")
        document_id = resolve_docx(ctx, document)
        data = feishu_request(ctx, "GET", f"/open-apis/docx/v1/documents/{segment(document_id)}/raw_content")
        content = data.get("content") or ""
        yield from self.done(content or "(The document is empty.)", None, document_id=document_id, content=content)
