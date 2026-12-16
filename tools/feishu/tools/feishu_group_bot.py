from collections.abc import Generator
from typing import Any

from dify_plugin import Tool
from dify_plugin.entities.tool import ToolInvokeMessage

from tools.group_bot import post, report


class FeishuGroupBotTool(Tool):
    def _invoke(self, tool_parameters: dict[str, Any]) -> Generator[ToolInvokeMessage, None, None]:
        """
        Send a text message to a group
        API document: https://open.feishu.cn/document/client-docs/bot-v3/add-custom-bot
        """
        content = tool_parameters.get("content", "")
        if content:
            error = post(
                tool_parameters.get("hook_key") or "",
                tool_parameters.get("sign_secret") or "",
                {"msg_type": "text", "content": {"text": content}},
            )
        else:
            error = "Invalid parameter content"
        yield from report(self, tool_parameters, "Text message sent successfully", error)
