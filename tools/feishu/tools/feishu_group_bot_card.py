import json
from collections.abc import Generator
from typing import Any

from dify_plugin import Tool
from dify_plugin.entities.tool import ToolInvokeMessage

from tools.group_bot import post, report


class FeishuGroupBotCardTool(Tool):
    def _invoke(self, tool_parameters: dict[str, Any]) -> Generator[ToolInvokeMessage, None, None]:
        """
        Send a card to a group
        API document: https://open.feishu.cn/document/feishu-cards/card-json-v2-structure
        """
        card = tool_parameters.get("card") or ""
        error = ""
        if isinstance(card, str):
            try:
                card = json.loads(card)
            except json.JSONDecodeError as e:
                error = f"Invalid parameter card, not valid JSON: {e}"
        if not error and not isinstance(card, dict):
            error = "Invalid parameter card: it must be a JSON object"
        if not error:
            error = post(
                tool_parameters.get("hook_key") or "",
                tool_parameters.get("sign_secret") or "",
                {"msg_type": "interactive", "card": card},
            )
        yield from report(self, tool_parameters, "Card sent successfully", error)
