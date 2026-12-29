from typing import Any

from dify_plugin import ToolProvider
from dify_plugin.errors.tool import ToolProviderCredentialValidationError
from tools._client import ExaError, post


class ExaProvider(ToolProvider):
    def _validate_credentials(self, credentials: dict[str, Any]) -> None:
        try:
            post(credentials, "/search", {"query": "test", "numResults": 1, "type": "auto"})
        except ExaError as exc:
            raise ToolProviderCredentialValidationError(str(exc)) from None
