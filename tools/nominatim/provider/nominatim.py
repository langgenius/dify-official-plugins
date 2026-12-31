from typing import Any

import requests
from dify_plugin import ToolProvider
from dify_plugin.errors.tool import ToolProviderCredentialValidationError


class NominatimProvider(ToolProvider):
    def _validate_credentials(self, credentials: dict[str, Any]) -> None:
        base_url = credentials.get("base_url", "https://nominatim.openstreetmap.org")
        try:
            response = requests.get(
                f"{base_url}/search",
                params={
                    "q": "London",
                    "format": "json",
                    "limit": 1,
                    "addressdetails": 1,
                },
                headers={"User-Agent": "DifyNominatimTool/1.0"},
                timeout=10,
            )
            response.raise_for_status()
            results = response.json()
        except (requests.RequestException, ValueError) as exc:
            raise ToolProviderCredentialValidationError(
                f"Nominatim search request failed: {exc}"
            ) from exc

        # A regional instance may have no matches for the validation query.
        if not isinstance(results, list):
            raise ToolProviderCredentialValidationError(
                "Expected a list of Nominatim search results"
            )
