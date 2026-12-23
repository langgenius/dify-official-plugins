from dify_plugin import ToolProvider
from feishu_api_utils import OpenPlatformOAuth, auth


class FeishuTaskProvider(OpenPlatformOAuth, ToolProvider):
    # User token scopes requested by the OAuth credential (offline_access is added).
    OAUTH_SCOPES = "task:task:read task:task:write"

    def _validate_credentials(self, credentials: dict) -> None:
        auth(credentials)
