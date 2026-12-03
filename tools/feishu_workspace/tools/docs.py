"""Helpers shared by the document tools."""

from tools.common import doc_token
from tools.feishu_client import FeishuError, feishu_request, segment


def resolve_docx(ctx, value: str) -> str:
    """A docx document_id from a docx token / URL or a wiki node token / URL whose page is a docx."""
    token, kind = doc_token(value, ("docx", "wiki"))
    if kind == "docx":
        return token
    try:
        node = feishu_request(ctx, "GET", "/open-apis/wiki/v2/spaces/get_node", params={"token": token}).get("node") or {}
    except FeishuError:
        if kind == "wiki":
            raise
        # A bare token that is not a wiki node: take it as a document ID.
        return token
    if node.get("obj_type") not in ("docx", None):
        raise FeishuError(f"That wiki page is a {node.get('obj_type')}, not a document.")
    return node.get("obj_token") or token


def paragraphs(text: str) -> list[dict]:
    return [
        {"block_type": 2, "text": {"elements": [{"text_run": {"content": line}}]}}
        for line in text.replace("\r\n", "\n").split("\n")
    ]


def append_paragraphs(ctx, document_id: str, text: str) -> int:
    """Append text to the end of the document, one paragraph per line (50 blocks per request)."""
    blocks = paragraphs(text)
    doc = segment(document_id)
    for start in range(0, len(blocks), 50):
        feishu_request(
            ctx, "POST", f"/open-apis/docx/v1/documents/{doc}/blocks/{doc}/children",
            params={"document_revision_id": -1}, json_body={"children": blocks[start:start + 50], "index": -1},
        )
    return len(blocks)
