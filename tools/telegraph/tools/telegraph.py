from collections.abc import Generator
from typing import Any

from dify_plugin import Tool
from dify_plugin.entities.tool import ToolInvokeMessage
from ytelegraph import TelegraphAPI


class TelegraphTool(Tool):
    def _invoke(self, tool_parameters: dict[str, Any]) -> Generator[ToolInvokeMessage]:
        access_token = self.runtime.credentials.get("telegraph_access_token")
        if not access_token or not access_token.strip():
            yield self.create_text_message("Failed to publish: Telegraph access token is required")
            return

        title = tool_parameters["p_title"]
        content = tool_parameters["p_content"]
        try:
            telegraph = TelegraphAPI(access_token)
            ph_link = telegraph.create_page_md(title, content)
        except Exception as e:
            yield self.create_text_message(f"Failed to publish: {e}")
            return
        yield self.create_link_message(ph_link)
