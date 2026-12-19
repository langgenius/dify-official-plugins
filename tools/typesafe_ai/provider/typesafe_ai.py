from typing import Any

from dify_plugin import ToolProvider
from dify_plugin.errors.tool import ToolProviderCredentialValidationError

from tools.jev_client import JevError, ask


class TypeSafeAIProvider(ToolProvider):
    def _validate_credentials(self, credentials: dict[str, Any]) -> None:
        # A gateway need not list models, so ask the cheapest real question instead.
        question = {"type": "noul", "instructions": "Is this a greeting?"}
        try:
            ask(credentials, "jev-latest", "Hello", {"greeting": question})
        except JevError as e:
            raise ToolProviderCredentialValidationError(str(e)) from e
