from collections.abc import Generator
from typing import Any

from dify_plugin import Tool
from dify_plugin.entities.tool import ToolInvokeMessage

from tools.user_auth import UserAuthError, UserSignIn, is_per_user


class KlingAISignOutTool(Tool):
    """Clear the current chat user's stored Kling AI OAuth session (per-user mode only)."""

    def _invoke(self, tool_parameters: dict[str, Any]) -> Generator[ToolInvokeMessage, None, None]:
        if not is_per_user(self.runtime.credentials):
            yield self.create_text_message(
                "Sign-out applies only to the 'Each user signs in (OAuth 2.1 + PKCE)' mode; "
                "workspace API keys and static OAuth tokens are managed in the plugin provider settings."
            )
            return

        user_id = getattr(self.runtime, "user_id", None)
        storage = getattr(getattr(self, "session", None), "storage", None)
        try:
            signed_out = UserSignIn(self.runtime.credentials, user_id, storage).sign_out()
        except UserAuthError as exc:
            yield self.create_text_message(str(exc))
            return

        yield self.create_text_message(
            "Signed out of Kling AI. The next Kling AI tool call will ask the user to sign in again."
            if signed_out
            else "No active Kling AI sign-in was stored for this user."
        )
