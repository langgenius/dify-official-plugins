from dify_plugin import Tool
from tools.common import FeishuTool
from tools.feishu_client import feishu_request, page_size, require, segment


class ListWikiNodesTool(FeishuTool, Tool):
    def run(self, ctx, p):
        (space_id,) = require(p, "space_id")
        data = feishu_request(
            ctx, "GET", f"/open-apis/wiki/v2/spaces/{segment(space_id)}/nodes",
            params={"parent_node_token": p.get("parent_node_token"), "page_size": page_size(p),
                    "page_token": p.get("page_token")},
        )
        items = [
            {"node_token": n.get("node_token", ""), "obj_token": n.get("obj_token", ""), "obj_type": n.get("obj_type", ""),
             "title": n.get("title", ""), "has_child": bool(n.get("has_child"))}
            for n in data.get("items") or []
        ]
        lines = [f"- [{n['obj_type']}] {n['title']} (node_token {n['node_token']}{', has children' if n['has_child'] else ''})"
                 for n in items]
        yield from self.done(
            (f"{len(items)} page(s):\n" + "\n".join(lines)) if items else "No pages here.",
            {"items": items, "page_token": data.get("page_token", "")},
            items=items, page_token=data.get("page_token") or "",
        )
