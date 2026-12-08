from typing import Any

import requests
from dify_plugin.errors.tool import ToolProviderCredentialValidationError
from dify_plugin.interfaces.datasource import DatasourceProvider


class JinaProvider(DatasourceProvider):
    def _validate_credentials(self, credentials: dict[str, Any]) -> None:
        api_key = (credentials.get("api_key") or "").strip()
        if not api_key:
            return

        try:
            response = requests.post(
                "https://r.jina.ai/",
                json={"url": "https://example.com"},
                headers={"Authorization": f"Bearer {api_key}"},
                timeout=30,
            )
        except requests.RequestException as error:
            raise ToolProviderCredentialValidationError(
                "Could not validate the Jina API key"
            ) from error

        if response.status_code == 200:
            return
        if response.status_code in {401, 403}:
            raise ToolProviderCredentialValidationError("API key is invalid")
        if response.status_code == 402:
            raise ToolProviderCredentialValidationError(
                "Jina API key has insufficient balance"
            )
        if response.status_code == 429:
            raise ToolProviderCredentialValidationError(
                "Jina API rate limit exceeded while validating the API key"
            )
        raise ToolProviderCredentialValidationError(
            f"Could not validate the Jina API key (HTTP {response.status_code})"
        )
