from dify_plugin import Tool
import json

from tools.common import FeishuTool
from tools.feishu_client import FeishuError, feishu_request, require

_ID_TYPES = ("chat_id", "open_id", "email", "user_id", "union_id")


class SendMessageTool(FeishuTool, Tool):
    def run(self, ctx, p):
        receive_id, text = require(p, "receive_id", "text")
        id_type = str(p.get("receive_id_type") or "chat_id").strip()
        if id_type not in _ID_TYPES:
            raise FeishuError(f"receive_id_type must be one of {', '.join(_ID_TYPES)}.")
        data = feishu_request(
            ctx, "POST", "/open-apis/im/v1/messages", params={"receive_id_type": id_type},
            json_body={"receive_id": receive_id, "msg_type": "text", "content": json.dumps({"text": text})},
        )
        sender = "as the signed-in user" if ctx.identity == "user" else "as the app (bot)"
        yield from self.done(f"Message sent {sender} (message_id {data.get('message_id', '')}).",
                             {"message_id": data.get("message_id", ""), "chat_id": data.get("chat_id", "")},
                             message_id=data.get("message_id") or "", chat_id=data.get("chat_id") or "")
