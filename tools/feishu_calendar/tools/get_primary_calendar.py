from collections.abc import Generator
from typing import Any
from dify_plugin.entities.tool import ToolInvokeMessage
from dify_plugin import Tool
from tools.feishu_api_utils import SignInAware, FeishuRequest


class GetPrimaryCalendarTool(SignInAware, Tool):
    def _invoke(self, tool_parameters: dict[str, Any]) -> Generator[ToolInvokeMessage, None, None]:
        app_id = self.runtime.credentials.get("app_id")
        app_secret = self.runtime.credentials.get("app_secret")
        client = FeishuRequest.for_tool(self)
        user_id_type = tool_parameters.get("user_id_type", "open_id")
        res = client.get_primary_calendar(user_id_type)
        yield self.create_json_message(res)
