from typing import Any

from dify_plugin import ToolProvider
from dify_plugin.errors.tool import ToolProviderCredentialValidationError

from tools._client import AnySearchClient, AnySearchError


class AnySearchProvider(ToolProvider):
    def _validate_credentials(self, credentials: dict[str, Any]) -> None:
        try:
            client = AnySearchClient(credentials)
            if client.api_key:
                client.get_domains()
        except AnySearchError as exc:
            raise ToolProviderCredentialValidationError(str(exc)) from None
