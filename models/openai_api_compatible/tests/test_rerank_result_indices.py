from unittest.mock import Mock

import pytest
from dify_plugin.entities.model.text_embedding import (
    MultiModalContent,
    MultiModalContentType,
)

from models.rerank.rerank import OpenAIRerankModel


@pytest.fixture(params=["text", "multimodal"])
def invoke(request, monkeypatch):
    model = OpenAIRerankModel(model_schemas=[])
    post = Mock()
    monkeypatch.setattr("models.rerank.rerank.requests.post", post)

    def run(results, docs=("Document A", "Document B", "Document C"), **options):
        post.return_value.json.return_value = {"results": results}
        credentials = {"endpoint_url": "https://example.invalid/v1"}
        if request.param == "text":
            result = model.invoke(
                "reranker", credentials, "query", list(docs), **options
            )
        else:
            query = MultiModalContent(
                content_type=MultiModalContentType.TEXT, content="query"
            )
            contents = [
                MultiModalContent(content_type=MultiModalContentType.TEXT, content=doc)
                for doc in docs
            ]
            result = model.invoke_multimodal(
                "reranker", credentials, query, contents, **options
            )

        if docs:
            post.assert_called_once()
        else:
            post.assert_not_called()
        return [(doc.index, doc.text, doc.score) for doc in result.docs]

    return run


@pytest.mark.parametrize(
    "fields",
    [
        pytest.param({"index": -1}, id="negative-one"),
        pytest.param({"index": -2}, id="negative-two"),
        pytest.param({"index": -3}, id="negative-document-count"),
        pytest.param({"index": -4}, id="below-negative-document-count"),
        pytest.param({"index": 3}, id="document-count"),
        pytest.param({}, id="missing"),
        pytest.param({"index": None}, id="null"),
        pytest.param({"index": "1"}, id="string"),
        pytest.param({"index": 1.0}, id="float"),
        pytest.param({"index": True}, id="true"),
        pytest.param({"index": False}, id="false"),
    ],
)
def test_invalid_index_does_not_displace_a_valid_result(invoke, fields):
    results = [
        {**fields, "relevance_score": 0.99},
        {"index": 1, "relevance_score": 0.80},
    ]
    assert invoke(results, top_n=1) == [(1, "Document B", 0.80)]


@pytest.mark.parametrize(
    ("options", "expected_indices"),
    [
        ({}, [2, 0, 1]),
        ({"top_n": 2}, [2, 0]),
        ({"top_n": 0}, []),
        ({"score_threshold": 0.7}, [2, 0]),
    ],
)
def test_valid_results_keep_their_document_and_score(invoke, options, expected_indices):
    scores = [0.7, 0.2, 0.9]
    docs = ["Document A", "Document B", "Document C"]
    results = [{"index": i, "relevance_score": score} for i, score in enumerate(scores)]
    assert invoke(results, docs=docs, **options) == [
        (i, docs[i], scores[i]) for i in expected_indices
    ]


def test_empty_documents_skip_http(invoke):
    assert invoke([], docs=[]) == []
