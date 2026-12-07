import sys
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from dify_plugin.entities.model import EmbeddingInputType
from dify_plugin.entities.model.text_embedding import EmbeddingUsage

_PLUGIN_DIR = Path(__file__).resolve().parent.parent
if str(_PLUGIN_DIR) not in sys.path:
    sys.path.insert(0, str(_PLUGIN_DIR))

from models.text_embedding import text_embedding as te  # noqa: E402

TongyiTextEmbeddingModel = te.TongyiTextEmbeddingModel

CREDENTIALS = {"dashscope_api_key": "test-key"}


class _TextResponse:
    def __init__(self) -> None:
        self.status_code = 200
        self.output = {"embeddings": [{"embedding": [0.1, 0.2, 0.3], "type": "text"}]}
        self.usage = {"total_tokens": 7}


def _usage() -> EmbeddingUsage:
    return EmbeddingUsage(
        tokens=0,
        total_tokens=0,
        unit_price=Decimal("0"),
        price_unit=Decimal("0"),
        total_price=Decimal("0"),
        currency="RMB",
        latency=0,
    )


def _model() -> TongyiTextEmbeddingModel:
    model = TongyiTextEmbeddingModel(model_schemas=MagicMock())
    model._get_context_size = MagicMock(return_value=8192)
    model._get_max_chunks = MagicMock(return_value=10)
    model._get_num_tokens_by_gpt2 = MagicMock(return_value=1)
    model._calc_response_usage = MagicMock(return_value=_usage())
    return model


@pytest.mark.parametrize(
    ("input_type", "text_type"),
    [(EmbeddingInputType.QUERY, "query"), (EmbeddingInputType.DOCUMENT, "document")],
)
@pytest.mark.parametrize("model_name", ["text-embedding-v3", "text-embedding-v4"])
def test_text_type_follows_input_type(model_name, input_type, text_type) -> None:
    # DashScope embeds search queries and stored texts differently for retrieval.
    with patch.object(te.dashscope.TextEmbedding, "call", return_value=_TextResponse()) as call:
        _model()._invoke(
            model=model_name,
            credentials=CREDENTIALS,
            texts=["how do I reset my password"],
            input_type=input_type,
        )

    assert call.call_args.kwargs["text_type"] == text_type


def test_text_type_defaults_to_document() -> None:
    with patch.object(te.dashscope.TextEmbedding, "call", return_value=_TextResponse()) as call:
        _model()._invoke(model="text-embedding-v4", credentials=CREDENTIALS, texts=["a"])

    assert call.call_args.kwargs["text_type"] == "document"
