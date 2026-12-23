from dify_plugin import ModelProvider

from maas_credentials import validate_maas_credentials


class HuaweiCloudMaasProvider(ModelProvider):
    def validate_provider_credentials(self, credentials: dict) -> None:
        validate_maas_credentials(credentials)
