from dify_plugin import ToolProvider
from feishu_api_utils import OpenPlatformOAuth, auth


class FeishuMessageProvider(OpenPlatformOAuth, ToolProvider):
    # User token scopes requested by the OAuth credential (offline_access is added).
    OAUTH_SCOPES = "sheets:spreadsheet drive:drive wiki:wiki"

    def _validate_credentials(self, credentials: dict) -> None:
        auth(credentials)
