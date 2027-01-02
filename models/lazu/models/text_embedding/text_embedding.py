from dify_plugin import OAICompatEmbeddingModel
from dify_plugin.entities.model import AIModelEntity, ModelPropertyKey
from dify_plugin.entities.model.text_embedding import TextEmbeddingResult

from models._credentials import normalize_endpoint_url, validate_model_access


class LazuTextEmbeddingModel(OAICompatEmbeddingModel):
    """OpenAI-compatible text embedding models served by Lazu."""

    def _resolved_credentials(self, credentials: dict) -> dict:
        return {
            **credentials,
            "endpoint_url": normalize_endpoint_url(credentials.get("endpoint_url")),
        }

    def validate_credentials(self, model: str, credentials: dict) -> None:
        validate_model_access(credentials, model)

    def _invoke(
        self,
        model: str,
        credentials: dict,
        texts: list[str],
        user: str | None = None,
    ) -> TextEmbeddingResult:
        return super()._invoke(
            model=model,
            credentials=self._resolved_credentials(credentials),
            texts=texts,
            user=user,
        )

    def get_customizable_model_schema(self, model: str, credentials: dict) -> AIModelEntity:
        entity = super().get_customizable_model_schema(
            model, self._resolved_credentials(credentials)
        )
        max_chunks = int(credentials.get("max_chunks") or 32)
        entity.model_properties[ModelPropertyKey.MAX_CHUNKS] = max(max_chunks, 1)
        return entity
