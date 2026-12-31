from typing import Any, Generator

from dify_plugin import Tool
from dify_plugin.entities.tool import ToolInvokeMessage

from tools._client import BattleTrainingError, get_live


class BattleTrainingLiveTool(Tool):
    """battle.training matches running right now."""

    def _invoke(
        self, tool_parameters: dict[str, Any]
    ) -> Generator[ToolInvokeMessage, None, None]:
        try:
            result = get_live(tool_parameters.get("limit") or 10)
        except BattleTrainingError as exc:
            yield self.create_text_message(str(exc))
            return
        yield self.create_json_message(result)
