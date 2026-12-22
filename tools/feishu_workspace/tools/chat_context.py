from dify_plugin import Tool

from tools.common import FeishuTool, parse_time
from tools.feishu_client import feishu_request, require
from tools.inbox_util import Names, chat_info, me, normalize


class ChatContextTool(FeishuTool, Tool):
    """Messages around a point in one chat or topic, oldest first, with names filled in."""

    user_only = True

    def run(self, ctx, p):
        (chat_id,) = require(p, "chat_id")
        tz = p.get("timezone")
        thread_id = str(p.get("thread_id") or "").strip()
        try:
            limit = max(1, min(int(p.get("limit") or 20), 50))
        except (TypeError, ValueError):
            limit = 20
        after = parse_time(p["after_time"], tz) if str(p.get("after_time") or "").strip() else None
        before = parse_time(p["before_time"], tz) if str(p.get("before_time") or "").strip() else None
        if thread_id:
            # 话题容器不支持按时间查：取回来再筛
            data = feishu_request(ctx, "GET", "/open-apis/im/v1/messages",
                                  params={"container_id_type": "thread", "container_id": thread_id, "sort_type": "ByCreateTimeAsc",
                                          "page_size": 50, "user_id_type": "open_id"})
            msgs = data.get("items") or []
        else:
            params = {"container_id_type": "chat", "container_id": chat_id, "sort_type": "ByCreateTimeDesc",
                      "page_size": limit, "user_id_type": "open_id"}
            if after is not None:
                params["start_time"] = after
            if before is not None:
                params["end_time"] = before
            data = feishu_request(ctx, "GET", "/open-apis/im/v1/messages", params=params)
            msgs = list(reversed(data.get("items") or []))
        if after is not None:
            msgs = [m for m in msgs if int(m.get("create_time") or 0) / 1000 >= after]
        if before is not None:
            msgs = [m for m in msgs if int(m.get("create_time") or 0) / 1000 <= before]
        msgs = msgs[-limit:]
        who = me(ctx)
        names = Names(ctx)
        names.fill([(m.get("sender") or {}).get("id", "") for m in msgs if (m.get("sender") or {}).get("sender_type") == "user"])
        chat = chat_info(ctx, chat_id, {})
        items = [normalize(m, who["open_id"], names, chat) for m in msgs]
        if chat.get("mode") == "p2p" and not chat.get("name"):
            other = next((x["sender_name"] for x in items if not x["is_me"] and x["sender_type"] == "user"), "")
            for x in items:
                x["chat_name"] = other
        lines = [f"- {x['create_time']} {x['sender_name']}: {x['text'][:300]}" for x in items]
        yield from self.done(
            (f"{len(items)} message(s), oldest first:\n" + "\n".join(lines)) if items else "No messages found.",
            {"items": items, "me_open_id": who["open_id"], "me_name": who["name"]},
            items=items, count=len(items), me_open_id=who["open_id"], me_name=who["name"],
        )
