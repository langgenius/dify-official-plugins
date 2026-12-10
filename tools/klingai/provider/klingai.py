from typing import Any

from dify_plugin import ToolProvider
from dify_plugin.errors.tool import ToolProviderCredentialValidationError


class KlingAIProvider(ToolProvider):
    """Validates Kling AI provider credentials without leaking secrets."""

    def _validate_credentials(self, credentials: dict[str, Any]) -> None:
        api_key = str(credentials.get("kling_api_key") or "").strip()
        if not api_key:
            raise ToolProviderCredentialValidationError("Kling AI API Key is required.")
