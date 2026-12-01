from dify_plugin import Tool
from tools.common import FeishuTool
from tools.feishu_client import feishu_request, page_size, require

_TYPES = {"doc", "docx", "sheet", "bitable", "mindnote", "file", "slides", "wiki"}


class SearchDocumentsTool(FeishuTool, Tool):
    user_only = True

    def run(self, ctx, p):
        (query,) = require(p, "query")
        body = {"search_key": query, "count": page_size(p), "offset": max(int(p.get("offset") or 0), 0)}
        types = [t.strip().lower() for t in str(p.get("docs_types") or "").split(",") if t.strip()]
        if types:
            body["docs_types"] = [t for t in types if t in _TYPES]
        data = feishu_request(ctx, "POST", "/open-apis/suite/docs-api/search/object", json_body=body)
        items = [
            {"token": d.get("docs_token", ""), "type": d.get("docs_type", ""), "title": d.get("title", ""),
             "owner_id": d.get("owner_id", "")}
            for d in data.get("docs_entities") or []
        ]
        lines = [f"- [{i['type']}] {i['title']} (token {i['token']})" for i in items]
        text = f"Found {len(items)} document(s) for '{query}'" + (":\n" + "\n".join(lines) if lines else ".")
        yield from self.done(text, {"items": items, "has_more": bool(data.get("has_more"))},
                             items=items, has_more=bool(data.get("has_more")))
