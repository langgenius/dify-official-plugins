from dify_plugin import ToolProvider
from tools.lark_api_utils import OpenPlatformOAuth, lark_auth


class LarkMessageAndGroupProvider(OpenPlatformOAuth, ToolProvider):
    # User token scopes requested by the OAuth credential (offline_access is added).
    OAUTH_SCOPES = "im:message im:message.send_as_user im:chat:readonly"

    def _validate_credentials(self, credentials: dict) -> None:
        lark_auth(credentials)
