"""Shared helpers for the inbox tools: message text, names, chat info, one normalized shape."""

import json
from datetime import datetime, timezone
from typing import Any

from tools.feishu_client import FeishuContext, FeishuError, feishu_request, segment

PLACEHOLDER = {"image": "[图片]", "audio": "[语音]", "media": "[视频]", "sticker": "[表情]", "share_chat": "[分享群]",
               "share_user": "[名片]", "merge_forward": "[合并转发]", "system": "[系统消息]", "email": "[邮件]",
               "share_calendar_event": "[日程]", "calendar": "[日程]", "video_chat": "[视频会议]", "location": "[位置]",
               "hongbao": "[红包]", "vote": "[投票]", "todo": "[任务]", "folder": "[文件夹]"}


def me(ctx: FeishuContext) -> dict[str, str]:
    data = feishu_request(ctx, "GET", "/open-apis/authen/v1/user_info")
    return {"open_id": data.get("open_id", ""), "name": data.get("name") or data.get("en_name") or ""}


def _post_text(content: Any) -> str:
    """Rich text ("post"): title + paragraphs of text / link / @ / image elements."""
    if isinstance(content, dict) and "content" not in content:
        # {"zh_cn": {...}, "en_us": {...}}: take the first language present
        content = next((v for v in content.values() if isinstance(v, dict)), {})
    if not isinstance(content, dict):
        return ""
    lines = [str(content.get("title") or "")] if content.get("title") else []
    for para in content.get("content") or []:
        parts = []
        for el in para or []:
            tag = el.get("tag")
            if tag in ("text", "md"):
                parts.append(str(el.get("text") or ""))
            elif tag == "a":
                parts.append(f"{el.get('text') or ''} ({el.get('href') or ''})")
            elif tag == "at":
                parts.append("@" + str(el.get("user_name") or el.get("user_id") or ""))
            elif tag == "img":
                parts.append("[图片]")
            elif tag == "media":
                parts.append("[视频]")
            elif tag == "emotion":
                parts.append(f"[{el.get('emoji_type') or '表情'}]")
            elif tag == "code_block":
                parts.append(str(el.get("text") or ""))
        lines.append("".join(parts))
    return "\n".join(x for x in lines if x)


def _card_text(content: Any) -> str:
    """Interactive cards: pull the visible strings out, roughly."""
    out: list[str] = []

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            for key in ("title", "content", "text"):
                v = node.get(key)
                if isinstance(v, str) and v.strip() and len(out) < 40:
                    out.append(v.strip())
            for v in node.values():
                if isinstance(v, (dict, list)):
                    walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(content)
    return "[卡片] " + " / ".join(dict.fromkeys(out))[:1500] if out else "[卡片]"


def message_text(msg_type: str, raw: str, mentions: list[dict]) -> str:
    try:
        content = json.loads(raw or "")
    except ValueError:
        content = raw
    if msg_type == "text":
        text = str((content or {}).get("text") if isinstance(content, dict) else content or "")
    elif msg_type == "post":
        text = _post_text(content)
    elif msg_type == "file":
        text = f"[文件] {(content or {}).get('file_name', '') if isinstance(content, dict) else ''}".strip()
    elif msg_type == "interactive":
        text = _card_text(content)
    else:
        text = PLACEHOLDER.get(msg_type, f"[{msg_type}]")
    for m in mentions or []:
        if m.get("key"):
            text = text.replace(m["key"], "@" + str(m.get("name") or ""))
    return text.replace("@_all", "@所有人")


class Names:
    """open_id -> name, looked up in batches of 10 (contact:user.basic_profile:readonly)."""

    def __init__(self, ctx: FeishuContext, known: dict[str, str] | None = None):
        self.ctx, self.map = ctx, dict(known or {})

    def fill(self, ids: list[str]) -> None:
        todo = [i for i in dict.fromkeys(ids) if i and i not in self.map and i.startswith("ou_")]
        for start in range(0, len(todo), 10):
            chunk = todo[start:start + 10]
            try:
                data = feishu_request(self.ctx, "POST", "/open-apis/contact/v3/users/basic_batch",
                                      params={"user_id_type": "open_id"}, json_body={"user_ids": chunk})
            except FeishuError:
                continue  # 查不到名字就显示 ID，不影响消息本身
            for u in data.get("users") or []:
                if u.get("user_id"):
                    self.map[u["user_id"]] = u.get("name") or (u.get("i18n_name") or {}).get("zh_cn") or u["user_id"]

    def get(self, open_id: str) -> str:
        return self.map.get(open_id, open_id)


def chat_info(ctx: FeishuContext, chat_id: str, cache: dict) -> dict[str, str]:
    if chat_id not in cache:
        try:
            data = feishu_request(ctx, "GET", f"/open-apis/im/v1/chats/{segment(chat_id)}", params={"user_id_type": "open_id"})
            cache[chat_id] = {"name": data.get("name", ""), "mode": data.get("chat_mode", "")}
        except FeishuError:
            cache[chat_id] = {"name": "", "mode": ""}
    return cache[chat_id]


def normalize(m: dict, me_id: str, names: Names, chat: dict[str, str], mode_hint: str = "") -> dict[str, Any]:
    sender = m.get("sender") or {}
    mentions = m.get("mentions") or []
    sid = sender.get("id", "")
    ms = int(m.get("create_time") or 0)
    mode = chat.get("mode") or mode_hint or ""
    chat_type = "p2p" if mode == "p2p" else "group"
    return {
        "message_id": m.get("message_id", ""),
        "chat_id": m.get("chat_id", ""),
        "chat_type": chat_type,
        "chat_name": chat.get("name", ""),
        "thread_id": m.get("thread_id", "") or "",
        "root_id": m.get("root_id", "") or "",
        "parent_id": m.get("parent_id", "") or "",
        "sender_id": sid,
        "sender_type": sender.get("sender_type", ""),
        "sender_name": "你" if sid and sid == me_id else (names.get(sid) if sender.get("sender_type") == "user" else "机器人"),
        "is_me": bool(sid and sid == me_id),
        "mentions_me": any(x.get("id") == me_id for x in mentions) or "@_all" in str((m.get("body") or {}).get("content") or ""),
        "mention_names": [str(x.get("name") or "") for x in mentions],
        "create_ts": ms / 1000,
        "create_time": datetime.fromtimestamp(ms / 1000, timezone.utc).isoformat() if ms else "",
        "msg_type": m.get("msg_type", ""),
        "deleted": bool(m.get("deleted")),
        "text": "" if m.get("deleted") else message_text(m.get("msg_type", ""), (m.get("body") or {}).get("content", ""), mentions)[:4000],
        "chat_link": f"https://applink.feishu.cn/client/chat/open?openChatId={m.get('chat_id', '')}",
    }
