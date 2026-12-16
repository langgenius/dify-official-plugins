from typing import Any

from dify_plugin import ToolProvider


class KeyValueStoreProvider(ToolProvider):
    def _validate_credentials(self, credentials: dict[str, Any]) -> None:
        """The store belongs to the workspace: there is nothing to sign in to."""
