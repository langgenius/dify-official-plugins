import httpx
from dify_plugin import ModelProvider
from dify_plugin.entities.model import ModelType
from dify_plugin.errors.model import CredentialsValidateFailedError

_PUBLIC_V2 = "https://api.modelarts-maas.com/v2"


class HuaweiCloudMaasProvider(ModelProvider):
    def validate_provider_credentials(self, credentials: dict) -> None:
        endpoint = credentials.get("maas_base_url", _PUBLIC_V2)
        if not isinstance(endpoint, str) or not endpoint.strip():
            raise CredentialsValidateFailedError("Missing MaaS endpoint.")
        if endpoint.rstrip("/") != _PUBLIC_V2:
            # Keep the legacy probe for custom deployments without the public list API.
            self.get_model_instance(ModelType.LLM).validate_credentials(
                model="openpangu-2.0-flash", credentials=credentials
            )
            return

        api_key = credentials.get("api_key")
        if not isinstance(api_key, str) or not api_key.strip():
            raise CredentialsValidateFailedError("Missing MaaS API key.")

        try:
            response = httpx.get(
                f"{_PUBLIC_V2}/models",
                headers={"Authorization": f"Bearer {api_key}"},
                timeout=10.0,
                follow_redirects=False,
            )
        except httpx.TimeoutException:
            raise CredentialsValidateFailedError("MaaS model list request timed out.") from None
        except (httpx.RequestError, UnicodeError):
            raise CredentialsValidateFailedError("Could not request the MaaS model list.") from None

        if response.status_code in (401, 403):
            raise CredentialsValidateFailedError(
                f"MaaS denied access to the model list (HTTP {response.status_code}). "
                "Check the API key and its permissions."
            )
        if response.status_code != 200:
            raise CredentialsValidateFailedError(
                f"MaaS model list request failed (HTTP {response.status_code})."
            )

        try:
            payload = response.json()
        except ValueError:
            raise CredentialsValidateFailedError("Invalid JSON in MaaS model list.") from None

        # Listing models verifies provider access independently of per-model activation.
        if (
            not isinstance(payload, dict)
            or "error" in payload
            or "error_code" in payload
            or payload.get("object") != "list"
            or not isinstance(payload.get("data"), list)
            or not all(
                isinstance(item, dict)
                and isinstance(item.get("id"), str)
                and item["id"].strip()
                for item in payload["data"]
            )
        ):
            raise CredentialsValidateFailedError("Invalid MaaS model list response.")
