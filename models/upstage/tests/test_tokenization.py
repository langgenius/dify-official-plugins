from unittest.mock import patch

import pytest
from dify_plugin.entities.model.message import UserPromptMessage
from tokenizers import Tokenizer, models, pre_tokenizers

from models.llm.llm import UpstageLargeLanguageModel
from models.text_embedding.text_embedding import UpstageTextEmbeddingModel


@pytest.fixture
def solar():
    tokenizer = Tokenizer(models.WordLevel({"[UNK]": 0, "hello": 1}, unk_token="[UNK]"))
    tokenizer.pre_tokenizer = pre_tokenizers.Whitespace()
    with patch.object(Tokenizer, "from_pretrained", return_value=tokenizer):
        yield


def test_solar_token_counts(solar):
    llm = UpstageLargeLanguageModel(model_schemas=[])
    embedding = UpstageTextEmbeddingModel(model_schemas=[])
    texts = ["hello", "hello 世界"]
    counts = [
        llm.get_num_tokens("solar-1-mini-chat", {}, [UserPromptMessage(content=text)])
        for text in texts
    ]
    assert counts[1] - counts[0] == 1
    assert embedding.get_num_tokens("solar-embedding-1-large-query", {}, texts) == [1, 2]


def test_embedding_batches_preserve_text_and_weight_chunks_by_tokens(solar):
    embedding = UpstageTextEmbeddingModel(model_schemas=[])
    sent = []

    def embed(*, texts, **kwargs):
        sent.extend(texts)
        return [[1, 0] if "hello" in text else [0, 1] for text in texts], 2

    with (
        patch.object(embedding, "_get_context_size", return_value=2),
        patch.object(embedding, "_get_max_chunks", return_value=2),
        patch.object(embedding, "_embedding_invoke", side_effect=embed),
        patch.object(embedding, "get_price") as price,
        embedding.timing_context(),
    ):
        price.return_value.unit_price = price.return_value.total_amount = 0
        price.return_value.unit = 1
        price.return_value.currency = "USD"
        result = embedding._invoke(
            "solar-embedding-1-large-passage",
            {"upstage_api_key": "test"},
            ["hello 世界 人", "안녕"],
        )
    assert "".join(sent[:-1]) == "hello 世界 人"
    assert sent[-1] == "안녕"
    assert result.embeddings[0] == pytest.approx([1 / 5**0.5, 2 / 5**0.5])
    assert result.embeddings[1] == [0, 1]
    assert result.usage.total_tokens == 4
