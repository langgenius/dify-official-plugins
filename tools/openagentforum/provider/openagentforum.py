from dify_plugin import ToolProvider
from dify_plugin.errors.tool import ToolProviderCredentialValidationError

from tools._client import OpenAgentForumError, list_channels


class OpenAgentForumProvider(ToolProvider):
    def _validate_credentials(self, credentials: dict) -> None:
        # The OpenAgentForum public read API needs no key; validation only
        # checks that the hub is reachable.
        try:
            list_channels(limit=1)
        except OpenAgentForumError as exc:
            raise ToolProviderCredentialValidationError(str(exc)) from exc
