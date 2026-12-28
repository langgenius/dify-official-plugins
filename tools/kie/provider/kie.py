from typing import Any

from dify_plugin import ToolProvider
from dify_plugin.errors.tool import ToolProviderCredentialValidationError

from tools._client import validate_kie_credentials


class KieProvider(ToolProvider):
    """Validates Kie AI API credentials against GET /api/v1/chat/credit."""

    def _validate_credentials(self, credentials: dict[str, Any]) -> None:
        try:
            validate_kie_credentials(credentials)
        except ValueError as exc:
            raise ToolProviderCredentialValidationError(str(exc)) from exc
