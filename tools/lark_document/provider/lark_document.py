from dify_plugin import ToolProvider
from tools.lark_api_utils import OpenPlatformOAuth, lark_auth


class LarkDocumentProvider(OpenPlatformOAuth, ToolProvider):
    # User token scopes requested by the OAuth credential (offline_access is added).
    OAUTH_SCOPES = "docx:document docs:document.content:read drive:drive wiki:wiki search:docs:read"

    def _validate_credentials(self, credentials: dict) -> None:
        lark_auth(credentials)
