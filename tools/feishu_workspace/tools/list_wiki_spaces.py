from dify_plugin import Tool
from tools.common import FeishuTool
from tools.feishu_client import feishu_request, page_size


class ListWikiSpacesTool(FeishuTool, Tool):
    def run(self, ctx, p):
        data = feishu_request(ctx, "GET", "/open-apis/wiki/v2/spaces",
                              params={"page_size": page_size(p), "page_token": p.get("page_token")})
        items = [{"space_id": s.get("space_id", ""), "name": s.get("name", ""), "description": s.get("description", "")}
                 for s in data.get("items") or []]
        lines = [f"- {s['name']} (space_id {s['space_id']})" for s in items]
        yield from self.done(
            (f"{len(items)} wiki space(s):\n" + "\n".join(lines)) if items else "No wiki spaces are visible.",
            {"items": items, "page_token": data.get("page_token", "")},
            items=items, page_token=data.get("page_token") or "",
        )
