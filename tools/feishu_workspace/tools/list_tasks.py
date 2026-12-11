from dify_plugin import Tool
from tools.common import FeishuTool, iso
from tools.feishu_client import feishu_request, page_size


class ListTasksTool(FeishuTool, Tool):
    user_only = True

    def run(self, ctx, p):
        params = {"type": "my_tasks", "page_size": page_size(p), "page_token": p.get("page_token"),
                  "user_id_type": "open_id"}
        if not p.get("include_completed"):
            params["completed"] = "false"
        data = feishu_request(ctx, "GET", "/open-apis/task/v2/tasks", params=params)
        tz = p.get("timezone")
        items = [
            {"guid": t.get("guid", ""), "summary": t.get("summary", ""),
             "due": iso(int((t.get("due") or {}).get("timestamp") or 0) // 1000, tz) if (t.get("due") or {}).get("timestamp") else "",
             "completed": str(t.get("completed_at") or "0") != "0", "url": t.get("url", "")}
            for t in data.get("items") or []
        ]
        lines = []
        for t in items:
            due = f" (due {t['due']})" if t["due"] else ""
            lines.append(f"- {'[x]' if t['completed'] else '[ ]'} {t['summary']}{due}")
        yield from self.done(
            (f"{len(items)} task(s):\n" + "\n".join(lines)) if items else "No tasks found.",
            {"items": items, "page_token": data.get("page_token", "")},
            items=items, page_token=data.get("page_token") or "",
        )
