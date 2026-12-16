"""What the tools share: how a key is kept, and how a problem is told."""

import hashlib
from typing import Any

from dify_plugin import Tool
from dify_plugin.errors.model import InvokeError

MAX_KEY_CHARS = 512
MAX_VALUE_BYTES = 1024 * 1024


class Store:
    def __init__(self, tool: Tool, parameters: dict[str, Any]):
        self.key = str(parameters.get("key") or "").strip()
        if not self.key:
            raise InvokeError("Please input key")
        if len(self.key) > MAX_KEY_CHARS:
            raise InvokeError(f"The key is too long: at most {MAX_KEY_CHARS} characters")
        self._storage = tool.session.storage
        # Dify limits which keys it takes and how long they are; a digest always fits.
        self._name = hashlib.sha256(self.key.encode()).hexdigest()

    def get(self) -> str | None:
        """The value, or None when nothing is stored: the storage fails on a key it does not have."""
        return self._storage.get(self._name).decode() if self._storage.exist(self._name) else None

    def set(self, value: str) -> None:
        data = value.encode()
        if len(data) > MAX_VALUE_BYTES:
            raise InvokeError(f"The value is too large: {len(data)} bytes, at most {MAX_VALUE_BYTES}")
        self._storage.set(self._name, data)

    def delete(self) -> bool:
        """Whether there was something to delete."""
        if not self._storage.exist(self._name):
            return False
        self._storage.delete(self._name)
        return True
