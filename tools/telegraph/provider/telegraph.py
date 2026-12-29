from typing import Any

import requests
from dify_plugin import ToolProvider
from dify_plugin.errors.tool import ToolProviderCredentialValidationError


class TelegraphProvider(ToolProvider):
    def _validate_credentials(self, credentials: dict[str, Any]) -> None:
        token = credentials.get("telegraph_access_token")
        if not token or not token.strip():
            raise ToolProviderCredentialValidationError("Telegraph access token is required")

        # The SDK can create an account when no token is supplied and hides API errors.
        try:
            response = requests.post(
                "https://api.telegra.ph/getAccountInfo",
                data={"access_token": token, "fields": '["short_name"]'},
                timeout=10,
            )
            response.raise_for_status()
            account = response.json()
        except requests.RequestException as exc:
            raise ToolProviderCredentialValidationError("Could not reach Telegraph") from exc

        if not isinstance(account, dict) or not account.get("ok") or not account.get("result"):
            raise ToolProviderCredentialValidationError("Could not verify the Telegraph access token")
