from dify_plugin.entities.model import ModelPropertyKey

from models.text_embedding.text_embedding import LazuTextEmbeddingModel


def test_embedding_credentials_default_endpoint() -> None:
    model = LazuTextEmbeddingModel(model_schemas=[])
    resolved = model._resolved_credentials({"api_key": "test-placeholder"})
    assert resolved["endpoint_url"] == "https://api.lazu.ai/v1"


def test_embedding_credentials_self_hosted_endpoint() -> None:
    model = LazuTextEmbeddingModel(model_schemas=[])
    resolved = model._resolved_credentials(
        {"api_key": "test-placeholder", "endpoint_url": "http://localhost:3001"}
    )
    assert resolved["endpoint_url"] == "http://localhost:3001/v1"


def test_customizable_embedding_schema_respects_max_chunks() -> None:
    model = LazuTextEmbeddingModel(model_schemas=[])
    entity = model.get_customizable_model_schema(
        "BAAI/bge-m3",
        {"api_key": "test-placeholder", "context_size": "8192", "max_chunks": "16"},
    )
    assert entity.model == "BAAI/bge-m3"
    assert entity.model_properties[ModelPropertyKey.MAX_CHUNKS] == 16
