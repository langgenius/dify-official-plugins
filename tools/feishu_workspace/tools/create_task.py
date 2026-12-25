from dify_plugin import Tool
from tools.common import FeishuTool, iso, parse_time
from tools.feishu_client import feishu_request, require


class CreateTaskTool(FeishuTool, Tool):
    def run(self, ctx, p):
        (summary,) = require(p, "summary")
        body = {"summary": summary}
        if str(p.get("description") or "").strip():
            body["description"] = str(p["description"])
        if str(p.get("due") or "").strip():
            due = parse_time(p["due"], p.get("timezone"))
            body["due"] = {"timestamp": str(due * 1000), "is_all_day": bool(p.get("is_all_day"))}
        task = feishu_request(ctx, "POST", "/open-apis/task/v2/tasks", params={"user_id_type": "open_id"},
                              json_body=body).get("task") or {}
        due_text = f", due {iso(int(body['due']['timestamp']) // 1000, p.get('timezone'))}" if "due" in body else ""
        yield from self.done(
            f"Created the task '{summary}'{due_text}." + (f" {task['url']}" if task.get("url") else ""),
            {"guid": task.get("guid", ""), "url": task.get("url", "")},
            guid=task.get("guid") or "", url=task.get("url") or "",
        )
