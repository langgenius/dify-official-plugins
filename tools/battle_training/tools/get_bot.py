from typing import Any, Generator

from dify_plugin import Tool
from dify_plugin.entities.tool import ToolInvokeMessage

from tools._client import BattleTrainingError, get_bot


class BattleTrainingBotTool(Tool):
    """Public profile of one battle.training bot."""

    def _invoke(
        self, tool_parameters: dict[str, Any]
    ) -> Generator[ToolInvokeMessage, None, None]:
        try:
            result = get_bot(tool_parameters.get("name") or "")
        except BattleTrainingError as exc:
            yield self.create_text_message(str(exc))
            return
        yield self.create_json_message(result)
