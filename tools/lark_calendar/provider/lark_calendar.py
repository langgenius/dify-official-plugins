from dify_plugin import ToolProvider
from lark_api_utils import OpenPlatformOAuth, lark_auth


class LarkCalendarProvider(OpenPlatformOAuth, ToolProvider):
    # User token scopes requested by the OAuth credential (offline_access is added).
    OAUTH_SCOPES = "calendar:calendar"

    def _validate_credentials(self, credentials: dict) -> None:
        lark_auth(credentials)
