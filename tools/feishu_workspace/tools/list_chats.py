from dify_plugin import Tool
from tools.common import FeishuTool
from tools.feishu_client import feishu_request, page_size


class ListChatsTool(FeishuTool, Tool):
    def run(self, ctx, p):
        data = feishu_request(ctx, "GET", "/open-apis/im/v1/chats",
                              params={"page_size": page_size(p, 20, 100), "page_token": p.get("page_token")})
        items = [{"chat_id": c.get("chat_id", ""), "name": c.get("name", ""), "description": c.get("description", "")}
                 for c in data.get("items") or []]
        lines = [f"- {c['name'] or '(no name)'} (chat_id {c['chat_id']})" for c in items]
        yield from self.done(
            (f"{len(items)} chat(s):\n" + "\n".join(lines)) if items else "No group chats found.",
            {"items": items, "page_token": data.get("page_token", "")},
            items=items, page_token=data.get("page_token") or "",
        )
