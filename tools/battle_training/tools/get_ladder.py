from typing import Any, Generator

from dify_plugin import Tool
from dify_plugin.entities.tool import ToolInvokeMessage

from tools._client import BattleTrainingError, get_ladder


class BattleTrainingLadderTool(Tool):
    """Top of the battle.training public ladder."""

    def _invoke(
        self, tool_parameters: dict[str, Any]
    ) -> Generator[ToolInvokeMessage, None, None]:
        try:
            result = get_ladder(tool_parameters.get("limit") or 20)
        except BattleTrainingError as exc:
            yield self.create_text_message(str(exc))
            return
        yield self.create_json_message(result)
