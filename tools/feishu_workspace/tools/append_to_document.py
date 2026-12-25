from dify_plugin import Tool
from tools.common import FeishuTool
from tools.docs import append_paragraphs, resolve_docx
from tools.feishu_client import require


class AppendToDocumentTool(FeishuTool, Tool):
    def run(self, ctx, p):
        document, content = require(p, "document", "content")
        document_id = resolve_docx(ctx, document)
        added = append_paragraphs(ctx, document_id, content)
        yield from self.done(f"Appended {added} paragraph(s) to document {document_id}.", None,
                             document_id=document_id, paragraphs=added)
