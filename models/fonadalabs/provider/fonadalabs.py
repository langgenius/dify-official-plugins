from collections.abc import Mapping

from dify_plugin import ModelProvider
from dify_plugin.entities.model import ModelType


class FonadaLabsProvider(ModelProvider):
    def validate_provider_credentials(self, credentials: Mapping) -> None:
        model = credentials.get("validate_model") or "kapture-v3"
        self.get_model_instance(ModelType.SPEECH2TEXT).validate_credentials(
            model=model, credentials=credentials
        )
