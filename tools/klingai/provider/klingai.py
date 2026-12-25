from typing import Any

from dify_plugin import ToolProvider
from dify_plugin.errors.tool import ToolProviderCredentialValidationError

from tools.user_auth import KLING_REGIONS, is_valid_redirect_uri, resolve_auth_mode


class KlingAIProvider(ToolProvider):
    """Validates Kling AI provider credentials across OAuth 2.1 + PKCE and OpenAPI Key modes."""

    def _validate_credentials(self, credentials: dict[str, Any]) -> None:
        domain = str(credentials.get("kling_domain") or "ai").strip().lower()
        if domain not in KLING_REGIONS:
            raise ToolProviderCredentialValidationError("Kling AI Region must be 'ai' (Global) or 'com' (China).")

        mode = resolve_auth_mode(credentials)
        if mode == "per_user":
            redirect_uri = str(credentials.get("oauth_redirect_uri") or "").strip()
            if not redirect_uri:
                raise ToolProviderCredentialValidationError(
                    "Sign-in Callback URL is required for 'Each user signs in (OAuth 2.1 + PKCE)' mode. "
                    "Create this plugin's Kling AI Sign-in endpoint first and paste its /klingai/callback URL."
                )
            if not is_valid_redirect_uri(redirect_uri):
                raise ToolProviderCredentialValidationError(
                    "Sign-in Callback URL must be an https:// URL (or http://localhost for local dev)."
                )
            return

        if mode == "oauth_token":
            token = str(credentials.get("oauth_access_token") or "").strip()
            if not token:
                raise ToolProviderCredentialValidationError("OAuth Bearer Token is required in 'oauth_token' mode.")
            return

        api_key = str(credentials.get("kling_api_key") or "").strip()
        if not api_key:
            raise ToolProviderCredentialValidationError("Kling AI API Key is required.")
