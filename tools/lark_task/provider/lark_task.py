from dify_plugin import ToolProvider
from tools.lark_api_utils import OpenPlatformOAuth, lark_auth


class LarkTaskProvider(OpenPlatformOAuth, ToolProvider):
    # User token scopes requested by the OAuth credential (offline_access is added).
    OAUTH_SCOPES = "task:task:read task:task:write"

    def _validate_credentials(self, credentials: dict) -> None:
        lark_auth(credentials)
