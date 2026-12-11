from dify_plugin import ToolProvider
from tools.feishu_api_utils import OpenPlatformOAuth, auth


class FeishuApprovalProvider(OpenPlatformOAuth, ToolProvider):
    # User token scopes requested by the OAuth credential (offline_access is added).
    OAUTH_SCOPES = "approval:approval"

    def _validate_credentials(self, credentials: dict) -> None:
        auth(credentials)
