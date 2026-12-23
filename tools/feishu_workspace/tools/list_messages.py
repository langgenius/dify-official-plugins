from dify_plugin import Tool
import json

from tools.common import FeishuTool, iso, parse_time
from tools.feishu_client import feishu_request, page_size, require


def _text_of(message: dict) -> str:
    raw = (message.get("body") or {}).get("content") or ""
    try:
        content = json.loads(raw)
    except ValueError:
        return raw
    if isinstance(content, dict) and "text" in content:
        return str(content["text"])
    return raw


class ListMessagesTool(FeishuTool, Tool):
    def run(self, ctx, p):
        (chat_id,) = require(p, "chat_id")
        tz = p.get("timezone")
        params = {"container_id_type": "chat", "container_id": chat_id, "sort_type": "ByCreateTimeDesc",
                  "page_size": page_size(p), "page_token": p.get("page_token")}
        if str(p.get("start_time") or "").strip():
            params["start_time"] = parse_time(p["start_time"], tz)
        if str(p.get("end_time") or "").strip():
            params["end_time"] = parse_time(p["end_time"], tz)
        data = feishu_request(ctx, "GET", "/open-apis/im/v1/messages", params=params)
        items = [
            {"message_id": m.get("message_id", ""), "msg_type": m.get("msg_type", ""),
             "sender_id": (m.get("sender") or {}).get("id", ""), "sender_type": (m.get("sender") or {}).get("sender_type", ""),
             "create_time": iso(int(m.get("create_time") or 0) // 1000, tz), "text": _text_of(m)}
            for m in data.get("items") or []
        ]
        lines = [f"- {m['create_time']} {m['sender_id']}: {m['text'][:500]}" for m in items]
        yield from self.done(
            (f"{len(items)} message(s), newest first:\n" + "\n".join(lines)) if items else "No messages found.",
            {"items": items, "page_token": data.get("page_token", "")},
            items=items, page_token=data.get("page_token") or "",
        )
