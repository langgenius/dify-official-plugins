from dify_plugin import Tool

from tools.common import FeishuTool, parse_time, zone
from tools.feishu_client import FeishuError, feishu_request, segment
from tools.inbox_util import Names, chat_info, me, normalize
from datetime import datetime


class NewMessagesTool(FeishuTool, Tool):
    """Every message the signed-in person can see in a time window: direct chats and groups, with names filled in."""

    user_only = True

    def run(self, ctx, p):
        tz = p.get("timezone")
        start = parse_time(p.get("start_time"), tz)
        end = parse_time(p["end_time"], tz) if str(p.get("end_time") or "").strip() else int(datetime.now().timestamp())
        if end <= start:
            raise FeishuError("end_time must be later than start_time.")
        try:
            limit = max(1, min(int(p.get("max_messages") or 100), 300))
        except (TypeError, ValueError):
            limit = 100
        chat_type = str(p.get("chat_type") or "all").strip()
        flt = {"time_range": {"start_time": datetime.fromtimestamp(start, zone(tz)).isoformat(timespec="seconds"),
                              "end_time": datetime.fromtimestamp(end, zone(tz)).isoformat(timespec="seconds")}}
        if chat_type in ("p2p", "group"):
            flt["chat_type"] = chat_type
        if p.get("only_at_me") in (True, "true", "True", 1):
            flt["is_at_me"] = True

        found, token = [], None
        while len(found) < limit:
            data = feishu_request(ctx, "POST", "/open-apis/im/v1/messages/search",
                                  params={"page_size": 30, "page_token": token, "user_id_type": "open_id"},
                                  json_body={"query": str(p.get("query") or ""), "filter": flt})
            for it in data.get("items") or []:
                meta = it.get("meta_data") or {}
                if meta.get("message_id") and meta["message_id"] not in [f["message_id"] for f in found]:
                    found.append(meta)
            token = data.get("page_token")
            if not data.get("has_more") or not token:
                break
        found = found[:limit]

        who = me(ctx)
        names, chats, raw = Names(ctx), {}, []
        for meta in found:
            try:
                data = feishu_request(ctx, "GET", f"/open-apis/im/v1/messages/{segment(meta['message_id'])}", params={"user_id_type": "open_id"})
            except FeishuError:
                continue
            for m in (data.get("items") or [])[:1]:
                raw.append((m, "p2p" if meta.get("is_p2p_chat") else "group"))
        names.fill([(m.get("sender") or {}).get("id", "") for m, _ in raw if (m.get("sender") or {}).get("sender_type") == "user"])
        items = [normalize(m, who["open_id"], names, chat_info(ctx, m.get("chat_id", ""), chats), hint) for m, hint in raw]
        # 单聊的会话名：对方的名字
        partner = {}
        for it in items:
            if it["chat_type"] == "p2p" and not it["is_me"] and it["sender_type"] == "user":
                partner.setdefault(it["chat_id"], it["sender_name"])
        for it in items:
            if it["chat_type"] == "p2p" and not it["chat_name"]:
                it["chat_name"] = partner.get(it["chat_id"], "")
        items.sort(key=lambda x: x["create_ts"])
        lines = [f"- {x['create_time']} [{'单聊' if x['chat_type'] == 'p2p' else '群'} {x['chat_name']}] {x['sender_name']}: {x['text'][:200]}" for x in items]
        yield from self.done(
            (f"{len(items)} message(s), oldest first:\n" + "\n".join(lines)) if items else "No messages in this window.",
            {"items": items, "me_open_id": who["open_id"], "me_name": who["name"]},
            items=items, count=len(items), me_open_id=who["open_id"], me_name=who["name"],
        )
