from typing import Any
from dify_plugin.errors.tool import ToolProviderCredentialValidationError
from tools.brave_search import BRAVE_BASE_URL, BraveSearchWrapper
from dify_plugin import ToolProvider


class BraveProvider(ToolProvider):
    def _validate_credentials(self, credentials: dict[str, Any]) -> None:
        api_key = credentials.get("brave_search_api_key")
        if not api_key:
            raise ToolProviderCredentialValidationError("Brave Search API key is required.")

        # Tool invocation converts request failures to messages, which validation would discard.
        try:
            wrapper = BraveSearchWrapper(
                api_key=api_key,
                base_url=credentials.get("base_url") or BRAVE_BASE_URL,
                search_kwargs={"count": 1},
            )
            wrapper.run("Sachin Tendulkar")
        except Exception as exc:
            raise ToolProviderCredentialValidationError(str(exc)) from exc
