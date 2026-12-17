from dify_plugin import Tool
from tools.common import FeishuTool, doc_token
from tools.docs import append_paragraphs
from tools.feishu_client import feishu_request, require


class CreateDocumentTool(FeishuTool, Tool):
    def run(self, ctx, p):
        (title,) = require(p, "title")
        body = {"title": title}
        if str(p.get("folder") or "").strip():
            body["folder_token"] = doc_token(p["folder"], ("folder",))[0]
        document = feishu_request(ctx, "POST", "/open-apis/docx/v1/documents", json_body=body).get("document") or {}
        document_id = document.get("document_id", "")
        added = append_paragraphs(ctx, document_id, str(p["content"])) if str(p.get("content") or "") else 0
        owner = "the signed-in user's" if ctx.identity == "user" else "the app's"
        yield from self.done(
            f"Created the document '{title}' (document_id {document_id}) in {owner} space"
            + (f" with {added} paragraph(s)." if added else "."),
            {"document_id": document_id, "title": title},
            document_id=document_id,
        )
