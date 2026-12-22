from collections.abc import Generator
from typing import Any

from dify_plugin import Tool
from dify_plugin.entities.tool import ToolInvokeMessage
from tools.feishu_api_utils import UserSignIn


class SignOutTool(Tool):
    """Forget the calling user's Feishu sign-in ("Each user signs in" mode)."""

    def _invoke(self, tool_parameters: dict[str, Any]) -> Generator[ToolInvokeMessage, None, None]:
        credentials = self.runtime.credentials
        if credentials.get("auth_mode") != "per_user" or credentials.get("access_token"):
            yield self.create_text_message("This credential does not use per-user sign-in; there is nothing to sign out of.")
            return
        signed_out = UserSignIn(credentials, self.runtime.user_id, self.session.storage).sign_out()
        yield self.create_text_message(
            "Signed out of Feishu. The next Feishu request will ask for a new sign-in."
            if signed_out
            else "There was no Feishu sign-in to remove."
        )
