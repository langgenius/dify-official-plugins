from types import SimpleNamespace
from unittest.mock import patch

import dashscope
import pytest
from dify_plugin.entities.model import EmbeddingInputType

from models.text_embedding.text_embedding import TongyiTextEmbeddingModel

CREDENTIALS = {"dashscope_api_key": "test-key"}


@pytest.fixture
def embedding_call():
    response = SimpleNamespace(
        output={"embeddings": [{"embedding": [0.1]}]}, usage={"total_tokens": 7}
    )
    with patch.object(dashscope.TextEmbedding, "call", return_value=response) as call:
        yield call


@pytest.mark.parametrize("model_name", ["text-embedding-v3", "text-embedding-v4"])
@pytest.mark.parametrize(
    "options, expected",
    [
        ({"input_type": EmbeddingInputType.QUERY}, "query"),
        ({"input_type": EmbeddingInputType.DOCUMENT}, "document"),
        ({}, "document"),
    ],
)
def test_text_type_across_batches(model_name, options, expected, embedding_call, monkeypatch):
    model = TongyiTextEmbeddingModel(model_schemas=[])
    monkeypatch.setattr(model, "_get_num_tokens_by_gpt2", len)

    result = model.invoke(model_name, CREDENTIALS, ["first", "second"], **options)

    assert [(c.kwargs["input"], c.kwargs["text_type"]) for c in embedding_call.call_args_list] == [
        ("first", expected),
        ("second", expected),
    ]
    assert result.usage.total_tokens == 14


def test_credential_validation_uses_document(embedding_call):
    model = TongyiTextEmbeddingModel(model_schemas=[])
    model.validate_credentials("text-embedding-v4", CREDENTIALS)
    assert embedding_call.call_args.kwargs["text_type"] == "document"
