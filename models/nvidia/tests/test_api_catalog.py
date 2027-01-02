"""Offline tests for the NVIDIA API Catalog plugin (models/nvidia).

Run from this directory with a plugin venv that has dify_plugin 0.10.2 and
pytest, e.g.:

    PYTHONPATH=. ../../nvidia_nim/.venv/bin/pytest tests -q

All HTTP is mocked; no live NVIDIA calls are made.
"""

import time
from pathlib import Path
from unittest.mock import patch

import pytest
import requests
import yaml
from dify_plugin.entities.model import (
    AIModelEntity,
    ModelFeature,
    ModelPropertyKey,
    ParameterType,
)
from dify_plugin.errors.model import (
    CredentialsValidateFailedError,
    InvokeBadRequestError,
    InvokeConnectionError,
    InvokeServerUnavailableError,
)

from models.common import (
    check_model_in_catalog,
    derive_rerank_url,
    fetch_catalog,
    ping_candidate_models,
    resolve_embedding_url,
    resolve_rerank_url,
)
from models.llm.llm import NVIDIALargeLanguageModel
from models.rerank.rerank import NvidiaRerankModel
from models.text_embedding.text_embedding import NvidiaTextEmbeddingModel
from provider.nvidia import NvidiaProvider

PLUGIN_ROOT = Path(__file__).resolve().parent.parent


def _stalling_pdf_child_entry(conn, raw, filename, max_pages):
    """Deterministic stall inside the PDF extraction child process.

    Top-level so multiprocessing (forkserver/spawn) can pickle it by
    reference and resolve it in the child, where parent-process
    monkeypatches of ``_extract_pdf_text_once`` would NOT be visible.
    If ``filename`` carries a ``#stall-marker=<path>`` suffix, write the
    marker first so the test can prove the stall began inside the child
    before the parent timeout fired. Sleeps far longer than any test
    timeout: passing therefore requires the parent to kill the child.
    """
    _, sep, marker = filename.partition("#stall-marker=")
    if sep:
        try:
            Path(marker).write_text("started", encoding="utf-8")
        except OSError:
            pass
    time.sleep(30)


class FakeResponse:
    encoding = "utf-8"

    def __init__(self, status_code=200, json_data=None, text=""):
        self.status_code = status_code
        self._json = json_data if json_data is not None else {}
        self.text = text or str(self._json)

    def json(self):
        return self._json

    def close(self):
        pass


def catalog_payload(*ids):
    return {
        "object": "list",
        "data": [{"id": model_id, "object": "model"} for model_id in ids],
    }


# ---------------------------------------------------------------------------
# models.common
# ---------------------------------------------------------------------------


def test_fetch_catalog_soft_on_network_error():
    with patch("requests.get", side_effect=requests.ConnectionError("down")):
        assert fetch_catalog(api_key="nvapi-x") is None


def test_check_model_hard_fail_with_suggestions():
    payload = catalog_payload("meta/llama-3.1-8b-instruct")
    with patch("requests.get", return_value=FakeResponse(200, payload)):
        with pytest.raises(CredentialsValidateFailedError, match="Did you mean"):
            check_model_in_catalog(
                "meta/llama-3.1-8b-instruc",
                "https://integrate.api.nvidia.com/v1",
                hard_fail=True,
            )


def test_check_model_soft_on_custom_endpoint():
    payload = catalog_payload("some/other")
    with patch("requests.get", return_value=FakeResponse(200, payload)):
        assert (
            check_model_in_catalog(
                "missing",
                "http://localhost:8000/v1",
                hard_fail=False,
            )
            is None
        )


def test_ping_candidates_preference_and_filter():
    catalog = {
        model_id: {}
        for model_id in (
            "qwen/qwen4-35b-a3b",
            "snowflake/arctic-embed-l",
            "nvidia/some-detector",
            "acme/chat-1",
        )
    }
    candidates = ping_candidate_models(catalog)
    assert candidates[0] == "qwen/qwen4-35b-a3b"
    assert "snowflake/arctic-embed-l" not in candidates
    assert "nvidia/some-detector" not in candidates
    assert len(candidates) == 2


def test_rerank_url_curated_derivation_and_override():
    assert derive_rerank_url("nvidia/llama-3.2-nv-rerankqa-1b-v2").endswith(
        "/retrieval/nvidia/llama-3_2-nv-rerankqa-1b-v2/reranking"
    )
    assert derive_rerank_url("nvidia/some-rerank-2.0").endswith(
        "/retrieval/nvidia/some-rerank-2_0/reranking"
    )
    assert (
        resolve_rerank_url(
            "nvidia/x", {"rerank_endpoint_url": "https://h/v1/reranking"}
        )
        == "https://h/v1/reranking"
    )
    assert resolve_rerank_url(
        "other/x-1.0", {"rerank_endpoint_url": "https://h/v9"}
    ).endswith("/retrieval/other/x-1_0/reranking")


def test_embedding_url_resolution():
    assert resolve_embedding_url("snowflake/arctic-embed-l", {}).endswith(
        "/retrieval/snowflake/arctic-embed-l/embeddings"
    )
    assert resolve_embedding_url("nvidia/some-embed", {}).endswith(
        "integrate.api.nvidia.com/v1/embeddings"
    )
    assert (
        resolve_embedding_url("acme/embed", {"embedding_endpoint_url": "https://h/e"})
        == "https://h/e"
    )
    assert resolve_embedding_url("acme/embed", {}).endswith(
        "/retrieval/acme/embed/embeddings"
    )


# ---------------------------------------------------------------------------
# provider validation (the 410 regression)
# ---------------------------------------------------------------------------


def _provider():
    return NvidiaProvider.__new__(NvidiaProvider)


def test_provider_validate_rejects_bad_key_from_catalog_401():
    with patch("requests.get", return_value=FakeResponse(401, {}, "bad key")):
        with pytest.raises(CredentialsValidateFailedError, match="Invalid API key"):
            _provider().validate_provider_credentials({"api_key": "nvapi-bad"})


def test_provider_validate_falls_back_when_first_ping_model_gone():
    catalog = FakeResponse(
        200, catalog_payload("qwen/qwen4-35b-a3b", "moonshotai/kimi-k3.1-pro")
    )
    inconclusive = FakeResponse(403, {}, "probe inconclusive")
    gone = FakeResponse(410, {}, "model gone")
    ok = FakeResponse(200, {"object": "chat.completion"})
    with (
        patch("requests.get", return_value=catalog),
        patch("requests.post", side_effect=[inconclusive, gone, ok]) as post,
    ):
        _provider().validate_provider_credentials({"api_key": "nvapi-good"})
    assert post.call_count == 3
    assert post.call_args_list[2].kwargs["json"]["model"] == "moonshotai/kimi-k3.1-pro"


def test_provider_validate_fast_path_embedding_probe_skips_chat():
    catalog = FakeResponse(200, catalog_payload("qwen/qwen4-35b-a3b"))
    embedding_ok = FakeResponse(200, {"data": [{"embedding": [0.1]}]})
    with (
        patch("requests.get", return_value=catalog),
        patch("requests.post", return_value=embedding_ok) as post,
    ):
        _provider().validate_provider_credentials({"api_key": "nvapi-good"})
    assert post.call_count == 1
    assert "arctic-embed-l/embeddings" in post.call_args.args[0]


def test_provider_validate_reports_last_failure_with_model():
    catalog = FakeResponse(200, catalog_payload("qwen/qwen4-35b-a3b"))
    with (
        patch("requests.get", return_value=catalog),
        patch("requests.post", return_value=FakeResponse(410, {}, "gone")),
    ):
        with pytest.raises(CredentialsValidateFailedError, match="410"):
            _provider().validate_provider_credentials({"api_key": "nvapi-good"})


# ---------------------------------------------------------------------------
# LLM
# ---------------------------------------------------------------------------


def test_llm_prepare_defaults():
    llm = NVIDIALargeLanguageModel([])
    credentials = {}
    llm._prepare_credentials(credentials)
    assert credentials["endpoint_url"] == "https://integrate.api.nvidia.com/v1"
    assert credentials["mode"] == "chat"


def test_llm_validate_pings_integrate_with_bearer():
    llm = NVIDIALargeLanguageModel([])
    catalog = FakeResponse(200, catalog_payload("qwen/qwen4-35b-a3b"))
    ok = FakeResponse(200, {"object": "chat.completion"})
    with (
        patch("requests.get", return_value=catalog),
        patch("requests.post", return_value=ok) as post,
    ):
        llm.validate_credentials("qwen/qwen4-35b-a3b", {"api_key": "nvapi-good"})
    url = post.call_args.args[0]
    assert url.endswith("/v1/chat/completions")
    assert post.call_args.kwargs["headers"]["Authorization"] == "Bearer nvapi-good"


def test_llm_validate_hard_fails_unknown_model_on_integrate():
    llm = NVIDIALargeLanguageModel([])
    catalog = FakeResponse(200, catalog_payload("qwen/qwen4-35b-a3b"))
    with patch("requests.get", return_value=catalog):
        with pytest.raises(CredentialsValidateFailedError, match="was not found"):
            llm.validate_credentials("qwen/nope", {"api_key": "nvapi-good"})


def test_llm_customizable_schema_enriched_from_catalog():
    llm = NVIDIALargeLanguageModel([])
    entry = {
        "context_window": 999424,
        "supports_tools": True,
        "supports_structured_output": True,
        "supports_thinking": True,
        "model_type": "vlm",
    }
    with patch("models.llm.llm.fetch_catalog", return_value={"m": entry}):
        entity = llm.get_customizable_model_schema("m", {})
    assert entity.model_properties[ModelPropertyKey.CONTEXT_SIZE] == 999424
    for feature in (
        ModelFeature.TOOL_CALL,
        ModelFeature.MULTI_TOOL_CALL,
        ModelFeature.VISION,
        ModelFeature.STRUCTURED_OUTPUT,
        ModelFeature.AGENT_THOUGHT,
    ):
        assert feature in entity.features


def test_provider_validate_stops_after_first_401():
    catalog = FakeResponse(
        200, catalog_payload("qwen/qwen4-35b-a3b", "moonshotai/kimi-k3.1-pro")
    )
    with (
        patch("requests.get", return_value=catalog),
        patch(
            "requests.post", return_value=FakeResponse(401, {}, "unauthorized")
        ) as post,
    ):
        with pytest.raises(CredentialsValidateFailedError, match="401"):
            _provider().validate_provider_credentials({"api_key": "nvapi-bad"})
    assert post.call_count == 1


def test_llm_customizable_schema_tolerates_empty_form_fields():
    llm = NVIDIALargeLanguageModel([])
    with patch("models.llm.llm.fetch_catalog", return_value=None):
        entity = llm.get_customizable_model_schema(
            "m", {"context_size": "", "max_tokens_to_sample": "", "mode": "chat"}
        )
    assert entity.model_properties[ModelPropertyKey.CONTEXT_SIZE] == 4096


def test_llm_customizable_schema_without_catalog_keeps_defaults():
    llm = NVIDIALargeLanguageModel([])
    with patch("models.llm.llm.fetch_catalog", return_value=None):
        entity = llm.get_customizable_model_schema(
            "m", {"context_size": "8192", "mode": "chat"}
        )
    assert entity.model_properties[ModelPropertyKey.CONTEXT_SIZE] == 8192


# ---------------------------------------------------------------------------
# Embeddings
# ---------------------------------------------------------------------------


def _embedding_response(embeddings, usage=None):
    data = [{"index": i, "embedding": vector} for i, vector in enumerate(embeddings)]
    payload = {"data": data}
    if usage is not None:
        payload["usage"] = {"total_tokens": usage}
    return FakeResponse(200, payload)


def test_embedding_batches_all_texts_and_restores_order():
    model = NvidiaTextEmbeddingModel([])
    shuffled = FakeResponse(
        200,
        {
            "data": [
                {"index": 1, "embedding": [0.0, 1.0]},
                {"index": 0, "embedding": [1.0, 0.0]},
            ],
            "usage": {"total_tokens": 42},
        },
    )
    with patch("requests.post", return_value=shuffled) as post:
        result = model._invoke(
            model="snowflake/arctic-embed-l",
            credentials={"api_key": "nvapi-good"},
            texts=["one", "two"],
        )
    sent = post.call_args.kwargs["json"]
    assert sent["input"] == ["one", "two"]
    assert sent["input_type"] == "passage"
    assert "arctic-embed-l/embeddings" in post.call_args.args[0]
    assert result.embeddings == [[1.0, 0.0], [0.0, 1.0]]
    assert result.usage.total_tokens == 42


def test_embedding_count_mismatch_raises():
    model = NvidiaTextEmbeddingModel([])
    with patch("requests.post", return_value=_embedding_response([[1.0]])):
        with pytest.raises(InvokeServerUnavailableError, match="count mismatch"):
            model._invoke(
                model="snowflake/arctic-embed-l",
                credentials={"api_key": "nvapi-good"},
                texts=["one", "two"],
            )


def test_embedding_retries_without_input_type_on_400():
    model = NvidiaTextEmbeddingModel([])
    rejected = FakeResponse(400, {}, "unknown field input_type")
    ok = _embedding_response([[1.0]], usage=3)
    with patch("requests.post", side_effect=[rejected, ok]) as post:
        result = model._invoke(
            model="snowflake/arctic-embed-l",
            credentials={"api_key": "nvapi-good"},
            texts=["one"],
        )
    assert result.embeddings == [[1.0]]
    assert "input_type" not in post.call_args_list[1].kwargs["json"]


def test_embedding_no_input_type_for_unknown_model():
    model = NvidiaTextEmbeddingModel([])
    with patch(
        "requests.post", return_value=_embedding_response([[1.0]], usage=1)
    ) as post:
        model._invoke(
            model="nvidia/some-embed",
            credentials={"api_key": "nvapi-good"},
            texts=["one"],
        )
    assert "input_type" not in post.call_args.kwargs["json"]
    assert post.call_args.args[0].endswith("/v1/embeddings")


# ---------------------------------------------------------------------------
# Rerank
# ---------------------------------------------------------------------------


def _rerank_response(rankings):
    return FakeResponse(200, {"rankings": rankings})


def test_rerank_uses_curated_endpoint_and_applies_threshold_and_top_n():
    model = NvidiaRerankModel([])
    response = _rerank_response(
        [
            {"index": 0, "logit": 2.0},
            {"index": 1, "logit": -2.0},
            {"index": 2, "logit": 0.5},
        ]
    )
    with patch("requests.post", return_value=response) as post:
        result = model._invoke(
            model="nvidia/llama-3.2-nv-rerankqa-1b-v2",
            credentials={"api_key": "nvapi-good"},
            query="q",
            docs=["a", "b", "c"],
            score_threshold=0.6,
            top_n=1,
        )
    assert post.call_args.args[0].endswith(
        "/retrieval/nvidia/llama-3_2-nv-rerankqa-1b-v2/reranking"
    )
    assert [doc.text for doc in result.docs] == ["a"]
    assert 0.88 < result.docs[0].score < 0.89


def test_rerank_derives_endpoint_for_custom_model():
    model = NvidiaRerankModel([])
    with patch("requests.post", return_value=_rerank_response([])) as post:
        model._invoke(
            model="nvidia/custom-rerank-1.5",
            credentials={"api_key": "nvapi-good"},
            query="q",
            docs=["a"],
        )
    assert post.call_args.args[0].endswith(
        "/retrieval/nvidia/custom-rerank-1_5/reranking"
    )


# ---------------------------------------------------------------------------
# Review fixes: routing precedence, parsing guards, credential hygiene
# ---------------------------------------------------------------------------


def _minimal_pdf_bytes(text: str) -> bytes:
    stream = f"BT /F1 24 Tf 72 720 Td ({text}) Tj ET".encode()
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length "
        + str(len(stream)).encode()
        + b" >>\nstream\n"
        + stream
        + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for index, obj in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{index} 0 obj\n".encode() + obj + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n".encode()
    out += b"0000000000 65535 f \n"
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode()
    out += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
        f"startxref\n{xref}\n%%EOF\n"
    ).encode()
    return bytes(out)


def test_document_pdf_converted_to_text_part():
    import base64

    from dify_plugin.entities.model.message import (
        DocumentPromptMessageContent,
        TextPromptMessageContent,
        UserPromptMessage,
    )

    llm = NVIDIALargeLanguageModel([])
    pdf_b64 = base64.b64encode(_minimal_pdf_bytes("Invoice total 42 EUR")).decode()
    message = UserPromptMessage(
        content=[
            TextPromptMessageContent(data="analisa isto"),
            DocumentPromptMessageContent(
                format="pdf",
                mime_type="application/pdf",
                base64_data=pdf_b64,
                filename="invoice.pdf",
            ),
        ]
    )
    converted = llm._convert_prompt_message_to_dict(message, {})
    assert converted["content"][0] == {"type": "text", "text": "analisa isto"}
    assert "[Document: invoice.pdf]" in converted["content"][1]["text"]
    assert "Invoice total 42 EUR" in converted["content"][1]["text"]


def test_document_text_and_data_uri_converted():
    import base64

    from dify_plugin.entities.model.message import (
        DocumentPromptMessageContent,
        UserPromptMessage,
    )

    llm = NVIDIALargeLanguageModel([])
    plain = base64.b64encode("hello document".encode()).decode()
    message = UserPromptMessage(
        content=[
            DocumentPromptMessageContent(
                format="txt",
                mime_type="text/plain",
                base64_data=plain,
                filename="notes.txt",
            ),
            DocumentPromptMessageContent(
                format="txt",
                mime_type="text/plain",
                url=f"data:text/plain;base64,{plain}",
                filename="notes2.txt",
            ),
        ]
    )
    converted = llm._convert_prompt_message_to_dict(message, {})
    assert "hello document" in converted["content"][0]["text"]
    assert "hello document" in converted["content"][1]["text"]


def test_document_image_only_pdf_inserts_note():
    import base64

    from dify_plugin.entities.model.message import (
        DocumentPromptMessageContent,
        UserPromptMessage,
    )

    llm = NVIDIALargeLanguageModel([])
    blank_b64 = base64.b64encode(_minimal_pdf_bytes("")).decode()
    message = UserPromptMessage(
        content=[
            DocumentPromptMessageContent(
                format="pdf",
                mime_type="application/pdf",
                base64_data=blank_b64,
                filename="scan.pdf",
            )
        ]
    )
    converted = llm._convert_prompt_message_to_dict(message, {})
    assert "no extractable text" in converted["content"][0]["text"]


def test_document_unsupported_type_raises():
    from dify_plugin.entities.model.message import (
        DocumentPromptMessageContent,
        UserPromptMessage,
    )

    llm = NVIDIALargeLanguageModel([])
    message = UserPromptMessage(
        content=[
            DocumentPromptMessageContent(
                format="zip",
                mime_type="application/zip",
                base64_data="AAAA",
                filename="archive.zip",
            )
        ]
    )
    with pytest.raises(InvokeBadRequestError, match="Unsupported document type"):
        llm._convert_prompt_message_to_dict(message, {})


def test_audio_block_raises_explicit_error():
    from dify_plugin.entities.model.message import (
        AudioPromptMessageContent,
        TextPromptMessageContent,
        UserPromptMessage,
    )

    llm = NVIDIALargeLanguageModel([])
    message = UserPromptMessage(
        content=[
            TextPromptMessageContent(data="ouve isto"),
            AudioPromptMessageContent(
                format="mp3", mime_type="audio/mpeg", base64_data="AAAA"
            ),
        ]
    )
    with pytest.raises(
        InvokeBadRequestError, match="Audio attachments are not supported"
    ):
        llm._convert_prompt_message_to_dict(message, {})


def test_document_url_private_address_rejected_before_fetch():
    from dify_plugin.entities.model.message import (
        DocumentPromptMessageContent,
        UserPromptMessage,
    )

    llm = NVIDIALargeLanguageModel([])
    message = UserPromptMessage(
        content=[
            DocumentPromptMessageContent(
                format="pdf",
                mime_type="application/pdf",
                url="http://127.0.0.1/internal.pdf",
                filename="x.pdf",
            )
        ]
    )
    with patch("requests.get") as get:
        with pytest.raises(InvokeBadRequestError, match="non-public"):
            llm._convert_prompt_message_to_dict(message, {})
    get.assert_not_called()


def test_document_url_redirect_to_private_rejected(monkeypatch):
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    from dify_plugin.entities.model.message import (
        DocumentPromptMessageContent,
        UserPromptMessage,
    )

    hits = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            hits.append(self.path)
            self.send_response(302)
            self.send_header("Location", "http://169.254.169.254/latest/meta-data/")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    # Allow the loopback test server as first hop only; every other URL
    # (incl. the redirect target) goes through the real validation.
    real_require = NVIDIALargeLanguageModel._require_public_document_url

    def fake_require(self, url, filename, deadline):
        if "127.0.0.1" in url:
            return None
        return real_require(self, url, filename, deadline)

    monkeypatch.setattr(
        NVIDIALargeLanguageModel, "_require_public_document_url", fake_require
    )
    llm = NVIDIALargeLanguageModel([])
    message = UserPromptMessage(
        content=[
            DocumentPromptMessageContent(
                format="pdf",
                mime_type="application/pdf",
                url=f"http://127.0.0.1:{server.server_address[1]}/doc.pdf",
                filename="doc.pdf",
            )
        ]
    )
    try:
        with pytest.raises(InvokeBadRequestError, match="non-public"):
            llm._convert_prompt_message_to_dict(message, {})
    finally:
        server.shutdown()
    assert hits == ["/doc.pdf"]


def test_document_data_uri_percent_decoded():
    from dify_plugin.entities.model.message import (
        DocumentPromptMessageContent,
        UserPromptMessage,
    )

    llm = NVIDIALargeLanguageModel([])
    message = UserPromptMessage(
        content=[
            DocumentPromptMessageContent(
                format="txt",
                mime_type="text/plain",
                url="data:text/plain,Hello%20Document",
                filename="notes.txt",
            )
        ]
    )
    converted = llm._convert_prompt_message_to_dict(message, {})
    assert "Hello Document" in converted["content"][0]["text"]


def test_document_docx_doctype_rejected():
    import base64
    import io
    import zipfile

    from dify_plugin.entities.model.message import (
        DocumentPromptMessageContent,
        UserPromptMessage,
    )

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(
            "word/document.xml",
            "<!DOCTYPE x [<!ENTITY a 'boom'>]><x><w:p><w:r><w:t>&a;</w:t>"
            "</w:r></w:p></x>",
        )
    llm = NVIDIALargeLanguageModel([])
    message = UserPromptMessage(
        content=[
            DocumentPromptMessageContent(
                format="docx",
                mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                base64_data=base64.b64encode(buffer.getvalue()).decode(),
                filename="evil.docx",
            )
        ]
    )
    with pytest.raises(InvokeBadRequestError, match="DOCTYPE"):
        llm._convert_prompt_message_to_dict(message, {})


def test_document_completion_mode_flattens_to_prompt():
    import base64
    import json

    from dify_plugin.entities.model.message import (
        DocumentPromptMessageContent,
        TextPromptMessageContent,
        UserPromptMessage,
    )

    llm = NVIDIALargeLanguageModel([])
    pdf_b64 = base64.b64encode(_minimal_pdf_bytes("Invoice total 42 EUR")).decode()
    payload = {
        "id": "cmpl-1",
        "object": "text_completion",
        "model": "m",
        "choices": [{"index": 0, "text": "ok", "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
    }
    catalog = FakeResponse(200, catalog_payload("m"))
    with (
        patch("requests.get", return_value=catalog),
        patch("requests.post", return_value=FakeResponse(200, payload)) as post,
    ):
        llm._invoke(
            model="m",
            credentials={"api_key": "nvapi-good", "mode": "completion"},
            prompt_messages=[
                UserPromptMessage(
                    content=[
                        TextPromptMessageContent(data="analisa isto"),
                        DocumentPromptMessageContent(
                            format="pdf",
                            mime_type="application/pdf",
                            base64_data=pdf_b64,
                            filename="invoice.pdf",
                        ),
                    ]
                )
            ],
            model_parameters={},
            stream=False,
        )
    sent = json.loads(post.call_args.kwargs["data"])
    assert "analisa isto" in sent["prompt"]
    assert "Invoice total 42 EUR" in sent["prompt"]


def test_document_docx_doctype_displaced_and_utf16_rejected():
    import base64
    import io
    import zipfile

    from dify_plugin.entities.model.message import (
        DocumentPromptMessageContent,
        UserPromptMessage,
    )

    llm = NVIDIALargeLanguageModel([])
    declaration = "<!DOCTYPE x [<!ENTITY a 'boom'>]>"
    body = "<x><w:p><w:r><w:t>&a;</w:t></w:r></w:p></x>"
    variants = [
        f"<!-- padding comment before declaration -->{declaration}{body}",
        f'<?xml version="1.0" encoding="UTF-16"?>{declaration}{body}',
        # Bare DOCTYPE without entities: only forbid_dtd=True catches this.
        f'<?xml version="1.0"?><!DOCTYPE x>{body}',
    ]
    for index, xml_text in enumerate(variants):
        xml_bytes = xml_text.encode("utf-16") if index == 1 else xml_text.encode()
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("word/document.xml", xml_bytes)
        message = UserPromptMessage(
            content=[
                DocumentPromptMessageContent(
                    format="docx",
                    mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    base64_data=base64.b64encode(buffer.getvalue()).decode(),
                    filename="evil.docx",
                )
            ]
        )
        with pytest.raises(InvokeBadRequestError, match="DOCTYPE"):
            llm._convert_prompt_message_to_dict(message, {})


def test_document_fetch_slow_headers_interrupted(monkeypatch):
    # Real socket: server drip-feeds response HEADERS, so the client is
    # blocked in getresponse() (not body read) when the deadline fires.
    # The wrapper must close the connection to interrupt it.
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    from dify_plugin.entities.model.message import (
        DocumentPromptMessageContent,
        UserPromptMessage,
    )

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path.startswith("/fast"):
                body = _minimal_pdf_bytes("Invoice total 42 EUR")
                self.send_response(200)
                self.send_header("Content-Type", "application/pdf")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            try:
                self.connection.sendall(
                    b"HTTP/1.1 200 OK\r\nContent-Type: application/pdf\r\n"
                    b"Content-Length: 100000\r\n"
                )
                for _ in range(200):
                    self.connection.sendall(b"X-Drip: y\r\n")
                    time.sleep(0.05)
                self.connection.sendall(b"\r\n" + b"x" * 100)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr("models.llm.llm.DOCUMENT_FETCH_TIMEOUT_SECONDS", 0.35)
    monkeypatch.setattr(
        NVIDIALargeLanguageModel,
        "_require_public_document_url",
        lambda self, url, filename, deadline: None,
    )
    llm = NVIDIALargeLanguageModel([])
    message = UserPromptMessage(
        content=[
            DocumentPromptMessageContent(
                format="pdf",
                mime_type="application/pdf",
                url=f"http://127.0.0.1:{server.server_address[1]}/doc.pdf",
                filename="doc.pdf",
            )
        ]
    )
    try:
        started = time.monotonic()
        with pytest.raises(InvokeConnectionError, match="Timed out"):
            llm._convert_prompt_message_to_dict(message, {})
        assert time.monotonic() - started < 5
        # Worker must have been interrupted (socket shutdown), freeing
        # its pool slot: a fast fetch succeeds right afterwards.
        fast_message = UserPromptMessage(
            content=[
                DocumentPromptMessageContent(
                    format="pdf",
                    mime_type="application/pdf",
                    url=f"http://127.0.0.1:{server.server_address[1]}/fast",
                    filename="doc.pdf",
                )
            ]
        )
        deadline_retry = time.monotonic() + 5
        while True:
            try:
                converted = llm._convert_prompt_message_to_dict(fast_message, {})
                break
            except InvokeConnectionError:
                assert time.monotonic() < deadline_retry
                time.sleep(0.1)
        assert "Invoice total 42 EUR" in converted["content"][0]["text"]
    finally:
        server.shutdown()
        time.sleep(0.5)


def test_document_fetch_error_does_not_leak_signed_url(monkeypatch):
    import threading
    import traceback as traceback_module
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    from dify_plugin.entities.model.message import (
        DocumentPromptMessageContent,
        UserPromptMessage,
    )

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(403)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(
        NVIDIALargeLanguageModel,
        "_require_public_document_url",
        lambda self, url, filename, deadline: None,
    )
    llm = NVIDIALargeLanguageModel([])
    signed_url = (
        f"http://127.0.0.1:{server.server_address[1]}/doc.pdf"
        "?timestamp=1&nonce=2&sign=SECRET"
    )
    message = UserPromptMessage(
        content=[
            DocumentPromptMessageContent(
                format="pdf",
                mime_type="application/pdf",
                url=signed_url,
                filename="doc.pdf",
            )
        ]
    )
    try:
        with pytest.raises(InvokeConnectionError) as excinfo:
            llm._convert_prompt_message_to_dict(message, {})
    finally:
        server.shutdown()
    assert "SECRET" not in str(excinfo.value)
    assert excinfo.value.__cause__ is None
    rendered = "".join(
        traceback_module.format_exception(
            type(excinfo.value), excinfo.value, excinfo.value.__traceback__
        )
    )
    assert "SECRET" not in rendered


def test_document_data_uri_oversized_percent_payload_rejected(monkeypatch):
    from dify_plugin.entities.model.message import (
        DocumentPromptMessageContent,
        UserPromptMessage,
    )

    monkeypatch.setattr("models.llm.llm.MAX_DOCUMENT_BYTES", 1024)
    llm = NVIDIALargeLanguageModel([])
    message = UserPromptMessage(
        content=[
            DocumentPromptMessageContent(
                format="txt",
                mime_type="text/plain",
                url="data:text/plain," + "x" * 5000,
                filename="notes.txt",
            )
        ]
    )
    with pytest.raises(InvokeBadRequestError, match="exceeds"):
        llm._convert_prompt_message_to_dict(message, {})


def test_document_data_uri_non_ascii_payload_bounded(monkeypatch):
    from dify_plugin.entities.model.message import (
        DocumentPromptMessageContent,
        UserPromptMessage,
    )

    monkeypatch.setattr("models.llm.llm.MAX_DOCUMENT_BYTES", 1024)
    llm = NVIDIALargeLanguageModel([])
    message = UserPromptMessage(
        content=[
            DocumentPromptMessageContent(
                format="txt",
                mime_type="text/plain",
                # 2000 chars -> 4000 UTF-8 bytes, over the 1024 cap.
                url="data:text/plain," + "é" * 2000,
                filename="notes.txt",
            )
        ]
    )
    with pytest.raises(InvokeBadRequestError, match="exceeds"):
        llm._convert_prompt_message_to_dict(message, {})


def test_document_docx_valid_extracted():
    import base64
    import io
    import zipfile

    from dify_plugin.entities.model.message import (
        DocumentPromptMessageContent,
        UserPromptMessage,
    )

    xml = (
        '<w:document xmlns:w="http://schemas.openxmlformats.org/'
        'wordprocessingml/2006/main"><w:body>'
        "<w:p><w:r><w:t>Invoice total 42 EUR</w:t></w:r></w:p>"
        "<w:p><w:r><w:t>Second line</w:t></w:r></w:p>"
        "</w:body></w:document>"
    )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("word/document.xml", xml)
    llm = NVIDIALargeLanguageModel([])
    message = UserPromptMessage(
        content=[
            DocumentPromptMessageContent(
                format="docx",
                mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                base64_data=base64.b64encode(buffer.getvalue()).decode(),
                filename="invoice.docx",
            )
        ]
    )
    converted = llm._convert_prompt_message_to_dict(message, {})
    text = converted["content"][0]["text"]
    assert "Invoice total 42 EUR" in text
    assert "Second line" in text


def test_document_url_slow_drip_real_socket_hits_deadline(monkeypatch):
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    from dify_plugin.entities.model.message import (
        DocumentPromptMessageContent,
        UserPromptMessage,
    )

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "application/pdf")
            self.end_headers()
            for _ in range(30):
                self.wfile.write(b"x")
                self.wfile.flush()
                time.sleep(0.1)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setattr("models.llm.llm.DOCUMENT_FETCH_TIMEOUT_SECONDS", 0.35)
    # Local test server is loopback by construction; bypass host
    # validation only (transport/deadline behavior is under test).
    monkeypatch.setattr(
        NVIDIALargeLanguageModel,
        "_require_public_document_url",
        lambda self, url, filename, deadline: None,
    )
    llm = NVIDIALargeLanguageModel([])
    message = UserPromptMessage(
        content=[
            DocumentPromptMessageContent(
                format="pdf",
                mime_type="application/pdf",
                url=f"http://127.0.0.1:{server.server_address[1]}/doc.pdf",
                filename="doc.pdf",
            )
        ]
    )
    try:
        started = time.monotonic()
        with pytest.raises(InvokeConnectionError, match="Timed out"):
            llm._convert_prompt_message_to_dict(message, {})
        assert time.monotonic() - started < 5
    finally:
        server.shutdown()
        # Let the abandoned fetch worker observe EOF/timeout and release
        # its pool slot before later tests run.
        time.sleep(0.5)


def test_document_docx_single_huge_paragraph_bounded():
    import base64
    import io
    import zipfile

    from dify_plugin.entities.model.message import (
        DocumentPromptMessageContent,
        UserPromptMessage,
    )

    runs = "".join("<w:r><w:t>word </w:t></w:r>" for _ in range(45000))
    xml = (
        '<w:document xmlns:w="http://schemas.openxmlformats.org/'
        f'wordprocessingml/2006/main"><w:body><w:p>{runs}</w:p>'
        "</w:body></w:document>"
    )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("word/document.xml", xml)
    llm = NVIDIALargeLanguageModel([])
    message = UserPromptMessage(
        content=[
            DocumentPromptMessageContent(
                format="docx",
                mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                base64_data=base64.b64encode(buffer.getvalue()).decode(),
                filename="big.docx",
            )
        ]
    )
    converted = llm._convert_prompt_message_to_dict(message, {})
    text = converted["content"][0]["text"]
    assert "word" in text
    assert len(text) < 210_000


def _two_page_pdf_bytes(text: str) -> bytes:
    stream = f"BT /F1 24 Tf 72 720 Td ({text}) Tj ET".encode()
    page = (
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>"
    )
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R 6 0 R] /Count 2 >>",
        page,
        b"<< /Length "
        + str(len(stream)).encode()
        + b" >>\nstream\n"
        + stream
        + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        page,
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for index, obj in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{index} 0 obj\n".encode() + obj + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n".encode()
    out += b"0000000000 65535 f \n"
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode()
    out += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
        f"startxref\n{xref}\n%%EOF\n"
    ).encode()
    return bytes(out)


def test_document_pdf_page_cap_marks_truncation(monkeypatch):
    import base64

    from dify_plugin.entities.model.message import (
        DocumentPromptMessageContent,
        UserPromptMessage,
    )

    llm = NVIDIALargeLanguageModel([])
    pdf_b64 = base64.b64encode(_two_page_pdf_bytes("Invoice total 42 EUR")).decode()

    def convert():
        message = UserPromptMessage(
            content=[
                DocumentPromptMessageContent(
                    format="pdf",
                    mime_type="application/pdf",
                    base64_data=pdf_b64,
                    filename="invoice.pdf",
                )
            ]
        )
        return llm._convert_prompt_message_to_dict(message, {})["content"][0]["text"]

    # Over cap (2 pages, cap 1): marker present, text extracted once.
    monkeypatch.setattr("models.llm.llm.MAX_PDF_PAGES", 1)
    text = convert()
    assert text.count("Invoice total 42 EUR") == 1
    assert "[... document truncated ...]" in text

    # Exact cap (2 pages, cap 2): complete document, no marker.
    monkeypatch.setattr("models.llm.llm.MAX_PDF_PAGES", 2)
    text = convert()
    assert text.count("Invoice total 42 EUR") == 2
    assert "[... document truncated ...]" not in text


def test_document_pdf_truncated_before_text_not_mislabeled(monkeypatch):
    import base64

    from dify_plugin.entities.model.message import (
        DocumentPromptMessageContent,
        UserPromptMessage,
    )

    # Two blank pages with cap 1: extraction stops before any text, so
    # the note must say "stopped early", not "image-only PDF".
    monkeypatch.setattr("models.llm.llm.MAX_PDF_PAGES", 1)
    llm = NVIDIALargeLanguageModel([])
    pdf_b64 = base64.b64encode(_two_page_pdf_bytes("")).decode()
    message = UserPromptMessage(
        content=[
            DocumentPromptMessageContent(
                format="pdf",
                mime_type="application/pdf",
                base64_data=pdf_b64,
                filename="blank.pdf",
            )
        ]
    )
    converted = llm._convert_prompt_message_to_dict(message, {})
    text = converted["content"][0]["text"]
    assert "stopped early" in text
    assert "image-only" not in text


def test_document_fetch_pool_saturated_fails_fast():
    from dify_plugin.entities.model.message import (
        DocumentPromptMessageContent,
        UserPromptMessage,
    )

    from models.llm.llm import _FETCH_SLOTS

    # Drain whatever slots are free (earlier tests may legitimately hold
    # one slot briefly while a timed-out worker finishes).
    acquired_count = 0
    while _FETCH_SLOTS.acquire(blocking=False):
        acquired_count += 1
    assert acquired_count >= 1
    llm = NVIDIALargeLanguageModel([])
    message = UserPromptMessage(
        content=[
            DocumentPromptMessageContent(
                format="pdf",
                mime_type="application/pdf",
                url="https://93.184.216.34/doc.pdf",
                filename="doc.pdf",
            )
        ]
    )
    try:
        with patch("socket.create_connection") as create_connection:
            with pytest.raises(InvokeConnectionError, match="Timed out"):
                llm._convert_prompt_message_to_dict(message, {})
        create_connection.assert_not_called()
    finally:
        for _ in range(acquired_count):
            _FETCH_SLOTS.release()


def test_document_docx_many_empty_runs_extracted():
    import base64
    import io
    import zipfile

    from dify_plugin.entities.model.message import (
        DocumentPromptMessageContent,
        UserPromptMessage,
    )

    empty_runs = "<w:r><w:t></w:t></w:r>" * 5000
    xml = (
        '<w:document xmlns:w="http://schemas.openxmlformats.org/'
        'wordprocessingml/2006/main"><w:body>'
        f"<w:p>{empty_runs}<w:r><w:t>real content here</w:t></w:r></w:p>"
        "</w:body></w:document>"
    )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("word/document.xml", xml)
    llm = NVIDIALargeLanguageModel([])
    message = UserPromptMessage(
        content=[
            DocumentPromptMessageContent(
                format="docx",
                mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                base64_data=base64.b64encode(buffer.getvalue()).decode(),
                filename="runs.docx",
            )
        ]
    )
    converted = llm._convert_prompt_message_to_dict(message, {})
    assert "real content here" in converted["content"][0]["text"]


@pytest.mark.parametrize("method", ["forkserver", "spawn"])
def test_document_pdf_extraction_pool_timeout(monkeypatch, tmp_path, method):
    import concurrent.futures
    import multiprocessing

    marker = tmp_path / "child-started.txt"
    filename = f"invoice.pdf#stall-marker={marker}"
    monkeypatch.setattr("models.llm.llm.PDF_EXTRACTION_TIMEOUT_SECONDS", 5)
    monkeypatch.setattr(
        "models.llm.llm._pdf_process_context",
        lambda: multiprocessing.get_context(method),
    )
    monkeypatch.setattr(
        "models.llm.llm._pdf_extract_child_entry", _stalling_pdf_child_entry
    )
    llm = NVIDIALargeLanguageModel([])
    started = time.monotonic()
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(llm._extract_pdf_text, b"%PDF-1.4", filename)
        deadline = time.monotonic() + 20
        while not marker.exists():
            assert time.monotonic() < deadline, "child never entered its stall"
            time.sleep(0.05)
        # The stall is running inside the child and the parent has not
        # timed out yet: the timeout below is caused by the stall, not
        # by child startup latency.
        assert not future.done()
        with pytest.raises(InvokeBadRequestError, match="Timed out extracting"):
            future.result(timeout=20)
    # Killed and reaped promptly instead of waiting out the 30s stall.
    assert time.monotonic() - started < 12


def test_document_pdf_thread_fallback_timeout(monkeypatch):
    def slow_once(self, raw, filename, max_pages=None):
        time.sleep(0.3)
        return "x"

    def unavailable_context():
        raise RuntimeError("no safe context in test")

    monkeypatch.setattr("models.llm.llm.PDF_EXTRACTION_TIMEOUT_SECONDS", 0.05)
    monkeypatch.setattr("models.llm.llm._pdf_process_context", unavailable_context)
    monkeypatch.setattr(NVIDIALargeLanguageModel, "_extract_pdf_text_once", slow_once)
    llm = NVIDIALargeLanguageModel([])
    started = time.monotonic()
    with pytest.raises(InvokeBadRequestError, match="Timed out extracting"):
        llm._extract_pdf_text(b"%PDF-1.4", "invoice.pdf")
    assert time.monotonic() - started < 2


def test_document_fetch_timeouts_recover_pool(monkeypatch):
    import concurrent.futures
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    from dify_plugin.entities.model.message import (
        DocumentPromptMessageContent,
        UserPromptMessage,
    )

    fast_pdf = _minimal_pdf_bytes("Invoice total 42 EUR")

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            try:
                if self.path.startswith("/slow"):
                    self.send_response(200)
                    self.send_header("Content-Type", "application/pdf")
                    self.send_header("Content-Length", "100000")
                    self.end_headers()
                    for _ in range(400):
                        self.wfile.write(b"x")
                        self.wfile.flush()
                        time.sleep(0.05)
                else:
                    self.send_response(200)
                    self.send_header("Content-Type", "application/pdf")
                    self.send_header("Content-Length", str(len(fast_pdf)))
                    self.end_headers()
                    self.wfile.write(fast_pdf)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr("models.llm.llm.DOCUMENT_FETCH_TIMEOUT_SECONDS", 0.35)
    monkeypatch.setattr(
        NVIDIALargeLanguageModel,
        "_require_public_document_url",
        lambda self, url, filename, deadline: None,
    )
    llm = NVIDIALargeLanguageModel([])
    port = server.server_address[1]

    def convert(path):
        message = UserPromptMessage(
            content=[
                DocumentPromptMessageContent(
                    format="pdf",
                    mime_type="application/pdf",
                    url=f"http://127.0.0.1:{port}{path}",
                    filename="doc.pdf",
                )
            ]
        )
        return llm._convert_prompt_message_to_dict(message, {})

    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            futures = [pool.submit(convert, "/slow") for _ in range(4)]
            for future in futures:
                with pytest.raises(InvokeConnectionError, match="Timed out"):
                    future.result(timeout=10)
        # Pool must recover: a fast fetch succeeds (retry briefly while
        # interrupted workers unwind and release their slots).
        deadline = time.monotonic() + 5
        while True:
            try:
                converted = convert("/fast")
                break
            except InvokeConnectionError:
                assert time.monotonic() < deadline
                time.sleep(0.1)
        assert "Invoice total 42 EUR" in converted["content"][0]["text"]
    finally:
        server.shutdown()


def test_document_docx_single_oversized_text_node_bounded():
    import base64
    import io
    import zipfile

    from dify_plugin.entities.model.message import (
        DocumentPromptMessageContent,
        UserPromptMessage,
    )

    xml = (
        '<w:document xmlns:w="http://schemas.openxmlformats.org/'
        'wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>'
        + "x" * 300_000
        + "</w:t></w:r></w:p></w:body></w:document>"
    )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("word/document.xml", xml)
    llm = NVIDIALargeLanguageModel([])
    message = UserPromptMessage(
        content=[
            DocumentPromptMessageContent(
                format="docx",
                mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                base64_data=base64.b64encode(buffer.getvalue()).decode(),
                filename="big.docx",
            )
        ]
    )
    converted = llm._convert_prompt_message_to_dict(message, {})
    text = converted["content"][0]["text"]
    assert "x" in text
    assert len(text) < 210_000
    assert "truncated" in text


def test_document_pdf_pool_recovers_after_timeouts(monkeypatch):
    import multiprocessing

    monkeypatch.setattr("models.llm.llm.PDF_EXTRACTION_TIMEOUT_SECONDS", 0.5)
    monkeypatch.setattr(
        "models.llm.llm._pdf_process_context",
        lambda: multiprocessing.get_context("forkserver"),
    )
    monkeypatch.setattr(
        "models.llm.llm._pdf_extract_child_entry", _stalling_pdf_child_entry
    )
    llm = NVIDIALargeLanguageModel([])
    for _ in range(3):
        with pytest.raises(InvokeBadRequestError, match="Timed out extracting"):
            llm._extract_pdf_text(b"%PDF-1.4", "invoice.pdf")
    # Each timed-out call above kills its stalled child and releases
    # its slot, so the next extraction after undo() is not starved
    # (true saturation/fail-fast admission is covered separately).
    monkeypatch.undo()
    deadline = time.monotonic() + 5
    while True:
        try:
            text = llm._extract_pdf_text(
                _minimal_pdf_bytes("Invoice total 42 EUR"), "invoice.pdf"
            )
            break
        except InvokeBadRequestError:
            assert time.monotonic() < deadline
            time.sleep(0.1)
    assert "Invoice total 42 EUR" in text


def test_require_public_url_uses_url_port_and_stream_type():
    import socket as socket_module

    llm = NVIDIALargeLanguageModel([])
    infos = llm._require_public_document_url(
        "https://93.184.216.34:8443/doc.pdf", "doc.pdf", time.monotonic() + 30
    )
    assert infos
    assert all(info[4][1] == 8443 for info in infos)
    assert all(info[1] == socket_module.SOCK_STREAM for info in infos)


def test_document_fetch_stalled_tls_interrupted_and_recovers(monkeypatch):
    import socket as socket_module
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    from dify_plugin.entities.model.message import (
        DocumentPromptMessageContent,
        UserPromptMessage,
    )

    stall_sock = socket_module.socket()
    stall_sock.setsockopt(socket_module.SOL_SOCKET, socket_module.SO_REUSEADDR, 1)
    stall_sock.bind(("127.0.0.1", 0))
    stall_sock.listen(5)
    stall_port = stall_sock.getsockname()[1]

    def stall_loop():
        while True:
            try:
                conn, _addr = stall_sock.accept()
            except OSError:
                return

            def _hold(c=conn):
                time.sleep(3)
                c.close()

            threading.Thread(target=_hold, daemon=True).start()

    threading.Thread(target=stall_loop, daemon=True).start()

    fast_pdf = _minimal_pdf_bytes("Invoice total 42 EUR")

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "application/pdf")
            self.send_header("Content-Length", str(len(fast_pdf)))
            self.end_headers()
            self.wfile.write(fast_pdf)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr("models.llm.llm.DOCUMENT_FETCH_TIMEOUT_SECONDS", 0.35)
    monkeypatch.setattr(
        NVIDIALargeLanguageModel,
        "_require_public_document_url",
        lambda self, url, filename, deadline: None,
    )
    llm = NVIDIALargeLanguageModel([])

    def convert(url):
        message = UserPromptMessage(
            content=[
                DocumentPromptMessageContent(
                    format="pdf",
                    mime_type="application/pdf",
                    url=url,
                    filename="doc.pdf",
                )
            ]
        )
        return llm._convert_prompt_message_to_dict(message, {})

    try:
        # Saturate ALL fetch workers with stalled TLS handshakes: every
        # attempt must time out, and the pool must recover afterwards.
        import concurrent.futures

        started = time.monotonic()
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            futures = [
                pool.submit(convert, f"https://127.0.0.1:{stall_port}/doc.pdf")
                for _ in range(4)
            ]
            for future in futures:
                with pytest.raises(InvokeConnectionError, match="Timed out"):
                    future.result(timeout=10)
        assert time.monotonic() - started < 5
        # Pool recovered: fast fetch succeeds right after the interrupt.
        deadline_retry = time.monotonic() + 5
        while True:
            try:
                converted = convert(f"http://127.0.0.1:{server.server_address[1]}/fast")
                break
            except InvokeConnectionError:
                assert time.monotonic() < deadline_retry
                time.sleep(0.1)
        assert "Invoice total 42 EUR" in converted["content"][0]["text"]
    finally:
        server.shutdown()
        stall_sock.close()


def test_document_fetch_multi_address_deadline_stops_attempts(monkeypatch):
    import socket as socket_module

    attempts = []

    class CountingSocket(socket_module.socket):
        def connect(self, addr):
            attempts.append(addr)
            if addr == ("203.0.113.1", 8443):
                time.sleep(0.4)
                raise OSError("timed out")
            return super().connect(addr)

    monkeypatch.setattr(socket_module, "socket", CountingSocket)
    monkeypatch.setattr("models.llm.llm.DOCUMENT_FETCH_TIMEOUT_SECONDS", 0.25)
    infos = [
        (
            socket_module.AF_INET,
            socket_module.SOCK_STREAM,
            6,
            "",
            ("203.0.113.1", 8443),
        ),
        (
            socket_module.AF_INET,
            socket_module.SOCK_STREAM,
            6,
            "",
            ("203.0.113.2", 8443),
        ),
    ]
    monkeypatch.setattr(
        NVIDIALargeLanguageModel,
        "_require_public_document_url",
        lambda self, url, filename, deadline: infos,
    )
    llm = NVIDIALargeLanguageModel([])
    started = time.monotonic()
    with pytest.raises(InvokeConnectionError, match="TimeoutError"):
        llm._fetch_document_bytes_once(
            "https://203.0.113.1:8443/doc.pdf", "doc.pdf", {}
        )
    assert time.monotonic() - started < 2
    # Deadline exceeded after the first candidate: no further attempts.
    assert attempts == [("203.0.113.1", 8443)]


def _xform_pdf_bytes(invocations: int) -> bytes:
    content = ("/Fx1 Do " * invocations).encode()
    form_stream = b"BT /F1 12 Tf 10 10 Td (hello) Tj ET"
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> /XObject << /Fx1 6 0 R >> >> >>",
        b"<< /Length "
        + str(len(content)).encode()
        + b" >>\nstream\n"
        + content
        + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Type /XObject /Subtype /Form /BBox [0 0 200 200] /Length "
        + str(len(form_stream)).encode()
        + b" /Resources << /Font << /F1 5 0 R >> >> >>\nstream\n"
        + form_stream
        + b"\nendstream",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for index, obj in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{index} 0 obj\n".encode() + obj + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n".encode()
    out += b"0000000000 65535 f \n"
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode()
    out += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
        f"startxref\n{xref}\n%%EOF\n"
    ).encode()
    return bytes(out)


def test_document_pdf_many_xform_invocations_capped():
    import base64

    from dify_plugin.entities.model.message import (
        DocumentPromptMessageContent,
        UserPromptMessage,
    )

    llm = NVIDIALargeLanguageModel([])
    pdf_b64 = base64.b64encode(_xform_pdf_bytes(150)).decode()
    message = UserPromptMessage(
        content=[
            DocumentPromptMessageContent(
                format="pdf",
                mime_type="application/pdf",
                base64_data=pdf_b64,
                filename="forms.pdf",
            )
        ]
    )
    converted = llm._convert_prompt_message_to_dict(message, {})
    text = converted["content"][0]["text"]
    # pypdf enforces the configured XObject invocation cap by skipping
    # invocations beyond the limit (with a logged warning), bounding
    # total form-processing work: exactly the first 100 forms extract.
    assert text.count("hello") == 100


def test_document_pdf_pool_saturation_fails_fast_and_recovers():
    from models.llm.llm import _PDF_SLOTS

    # Drain whatever slots are free (earlier tests may legitimately hold
    # a slot briefly while a timed-out worker finishes).
    acquired_count = 0
    while _PDF_SLOTS.acquire(blocking=False):
        acquired_count += 1
    assert acquired_count >= 1
    llm = NVIDIALargeLanguageModel([])
    try:
        started = time.monotonic()
        with pytest.raises(InvokeBadRequestError, match="Timed out extracting"):
            llm._extract_pdf_text(
                _minimal_pdf_bytes("Invoice total 42 EUR"), "invoice.pdf"
            )
        assert time.monotonic() - started < 2
    finally:
        for _ in range(acquired_count):
            _PDF_SLOTS.release()
    text = llm._extract_pdf_text(
        _minimal_pdf_bytes("Invoice total 42 EUR"), "invoice.pdf"
    )
    assert "Invoice total 42 EUR" in text


def test_document_url_download_cap_enforced_while_streaming(monkeypatch):
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    from dify_plugin.entities.model.message import (
        DocumentPromptMessageContent,
        UserPromptMessage,
    )

    from models.llm.llm import MAX_DOCUMENT_BYTES

    body = b"x" * (MAX_DOCUMENT_BYTES + 1)

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            try:
                self.send_response(200)
                self.send_header("Content-Type", "application/pdf")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(
        NVIDIALargeLanguageModel,
        "_require_public_document_url",
        lambda self, url, filename, deadline: None,
    )
    llm = NVIDIALargeLanguageModel([])
    message = UserPromptMessage(
        content=[
            DocumentPromptMessageContent(
                format="pdf",
                mime_type="application/pdf",
                url=f"http://127.0.0.1:{server.server_address[1]}/big.pdf",
                filename="big.pdf",
            )
        ]
    )
    try:
        with pytest.raises(InvokeBadRequestError, match="exceeds"):
            llm._convert_prompt_message_to_dict(message, {})
    finally:
        server.shutdown()


def test_document_docx_oversized_entry_rejected():
    import base64
    import io
    import zipfile

    from dify_plugin.entities.model.message import (
        DocumentPromptMessageContent,
        UserPromptMessage,
    )

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(
            "word/document.xml", "<x>" + "a" * (20 * 1024 * 1024 + 1) + "</x>"
        )
    llm = NVIDIALargeLanguageModel([])
    message = UserPromptMessage(
        content=[
            DocumentPromptMessageContent(
                format="docx",
                mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                base64_data=base64.b64encode(buffer.getvalue()).decode(),
                filename="big.docx",
            )
        ]
    )
    with pytest.raises(InvokeBadRequestError, match="too large"):
        llm._convert_prompt_message_to_dict(message, {})


def test_rerank_override_beats_curated_map():
    url = resolve_rerank_url(
        "nvidia/llama-3.2-nv-rerankqa-1b-v2",
        {"rerank_endpoint_url": "http://local-nim:8000/v1"},
    )
    assert url == (
        "http://local-nim:8000/v1/retrieval/nvidia/"
        "llama-3_2-nv-rerankqa-1b-v2/reranking"
    )


def test_embedding_custom_endpoint_for_partner_org():
    url = resolve_embedding_url(
        "baai/bge-m3", {"endpoint_url": "http://local-nim:8000/v1"}
    )
    assert url == "http://local-nim:8000/v1/embeddings"


def test_ping_candidates_fall_back_when_catalog_has_only_non_chat():
    catalog = {"snowflake/arctic-embed-l": {}, "nvidia/some-detector": {}}
    candidates = ping_candidate_models(catalog)
    assert candidates
    assert candidates[0] == "qwen/qwen4-35b-a3b"


def test_provider_validate_aggregates_candidate_errors():
    catalog = FakeResponse(
        200, catalog_payload("qwen/qwen4-35b-a3b", "moonshotai/kimi-k3.1-pro")
    )
    with (
        patch("requests.get", return_value=catalog),
        patch("requests.post", return_value=FakeResponse(410, {}, "gone")),
    ):
        with pytest.raises(CredentialsValidateFailedError) as excinfo:
            _provider().validate_provider_credentials({"api_key": "nvapi-good"})
    message = str(excinfo.value)
    assert "qwen/qwen4-35b-a3b" in message
    assert "moonshotai/kimi-k3.1-pro" in message


def test_llm_schema_noninteger_fields_do_not_crash():
    llm = NVIDIALargeLanguageModel([])
    with patch("models.llm.llm.fetch_catalog", return_value=None):
        entity = llm.get_customizable_model_schema(
            "m",
            {"context_size": "abc", "max_tokens_to_sample": "x", "mode": "chat"},
        )
    assert entity.model_properties[ModelPropertyKey.CONTEXT_SIZE] == 4096


def test_llm_schema_preserves_user_context_size():
    llm = NVIDIALargeLanguageModel([])
    entry = {"context_window": 999424}
    with patch("models.llm.llm.fetch_catalog", return_value={"m": entry}):
        entity = llm.get_customizable_model_schema("m", {"context_size": "16384"})
    assert entity.model_properties[ModelPropertyKey.CONTEXT_SIZE] == 16384


def test_embedding_malformed_response_raises_server_unavailable():
    model = NvidiaTextEmbeddingModel([])
    broken = FakeResponse(200, {"data": [{"index": 0}]})
    with patch("requests.post", return_value=broken):
        with pytest.raises(InvokeServerUnavailableError):
            model._invoke(
                model="nvidia/some-embed",
                credentials={"api_key": "nvapi-good"},
                texts=["one"],
            )


def test_embedding_reverse_retry_adds_input_type():
    model = NvidiaTextEmbeddingModel([])
    needs_field = FakeResponse(400, {}, "input_type is required")
    ok = _embedding_response([[1.0]], usage=1)
    with patch("requests.post", side_effect=[needs_field, ok]) as post:
        model._invoke(
            model="nvidia/some-embed-2",
            credentials={"api_key": "nvapi-good"},
            texts=["one"],
        )
    assert post.call_args_list[1].kwargs["json"]["input_type"] == "passage"


def test_embedding_strips_api_key_whitespace():
    model = NvidiaTextEmbeddingModel([])
    with patch(
        "requests.post", return_value=_embedding_response([[1.0]], usage=1)
    ) as post:
        model._invoke(
            model="nvidia/some-embed",
            credentials={"api_key": "  nvapi-good\n"},
            texts=["one"],
        )
    assert post.call_args.kwargs["headers"]["Authorization"] == "Bearer nvapi-good"


def test_rerank_skips_missing_or_bad_scores_and_accepts_score_field():
    model = NvidiaRerankModel([])
    response = _rerank_response(
        [
            {"index": 0},
            {"index": 1, "score": 0.7},
            {"index": 2, "logit": "bad"},
            {"index": 3, "logit": 2.0},
        ]
    )
    with patch("requests.post", return_value=response):
        result = model._invoke(
            model="nvidia/custom-rerank",
            credentials={"api_key": "nvapi-good"},
            query="q",
            docs=["a", "b", "c", "d"],
        )
    assert [doc.text for doc in result.docs] == ["d", "b"]
    assert result.docs[1].score == pytest.approx(0.7)


# ---------------------------------------------------------------------------
# Predefined YAML sanity
# ---------------------------------------------------------------------------


def _load_yamls(subdir):
    yamls = {}
    for path in sorted((PLUGIN_ROOT / "models" / subdir).glob("*.yaml")):
        if path.name == "_position.yaml":
            continue
        yamls[path.name] = yaml.safe_load(path.read_text())
    return yamls


def test_new_llm_yamls_have_verified_configs():
    yamls = _load_yamls("llm")
    by_model = {data["model"]: data for data in yamls.values()}
    assert (
        by_model["moonshotai/kimi-k3.1-pro"]["model_properties"]["context_size"]
        == 1048576
    )
    assert "vision" in by_model["moonshotai/kimi-k3.1-pro"]["features"]
    assert (
        by_model["nvidia/nemotron-3-ultra-550b-a55b"]["model_properties"][
            "context_size"
        ]
        == 1048576
    )
    assert "vision" not in by_model["nvidia/nemotron-3-ultra-550b-a55b"]["features"]
    assert by_model["z-ai/glm-5.3-flash"]["model_properties"]["context_size"] == 1048576
    super_vl = by_model["nvidia/nemotron-3.5-super-vl-120b-a12b"]
    assert super_vl["model_properties"]["context_size"] == 262144
    assert "vision" in super_vl["features"] and "video" in super_vl["features"]
    assert (
        by_model["nvidia/nemotron-3.5-bolt-e4b"]["model_properties"]["context_size"]
        == 65536
    )
    assert "structured-output" not in by_model["poolside/laguna-xs-2.1"]["features"]

    def rule(data, name):
        return next(r for r in data["parameter_rules"] if r["name"] == name)

    # Defaults captured from the official API schemas where published.
    ultra = by_model["nvidia/nemotron-3-ultra-550b-a55b"]
    assert rule(ultra, "temperature")["default"] == 1
    assert rule(ultra, "top_p")["default"] == 0.95
    assert rule(ultra, "max_tokens")["default"] == 16384
    assert rule(ultra, "max_tokens")["max"] == 32768
    assert rule(super_vl, "max_tokens")["default"] == 16384
    assert rule(super_vl, "max_tokens")["max"] == 131072
    glm = by_model["z-ai/glm-5.3-flash"]
    assert rule(glm, "temperature")["default"] == 0.5
    assert rule(glm, "max_tokens")["default"] == 1024
    # Not captured from any official schema: no preset default shipped.
    kimi = by_model["moonshotai/kimi-k3.1-pro"]
    assert "default" not in rule(kimi, "temperature")
    assert "default" not in rule(kimi, "max_tokens")
    # Inkling 2 Mini: defaults + reasoning_effort enum from its official
    # API reference schema (apireference.md, fetched 2026-12-19).
    inkling = by_model["thinkingmachines/inkling-2-mini"]
    assert rule(inkling, "temperature")["default"] == 1
    assert rule(inkling, "temperature")["max"] == 2
    assert rule(inkling, "top_p")["default"] == 1
    # Official schema uses exclusiveMinimum 0 for top_p.
    assert rule(inkling, "top_p")["min"] == 0.01
    assert rule(inkling, "max_tokens")["default"] == 1024
    effort = rule(inkling, "reasoning_effort")
    assert effort["type"] == "string"
    assert effort["options"] == [
        "none",
        "minimal",
        "low",
        "medium",
        "high",
        "xhigh",
        "max",
    ]
    assert "default" not in effort


def test_thinking_toggle_only_on_verified_models():
    # Only models whose official references verify enable_thinking=false
    # carry the toggle. Step 5's schema explicitly forbids disabling
    # reasoning; the rest are unverified.
    yamls = _load_yamls("llm")
    verified_files = {
        "nemotron-3-ultra-550b-a55b.yaml",
        "nemotron-3-5-super-vl-120b-a12b.yaml",
        "nemotron-3-5-lightning-30b-a3b.yaml",
        "nemotron-3-5-bolt-e4b.yaml",
    }
    new_files = {
        "kimi-k3-1-pro.yaml",
        "qwen4-35b-a3b.yaml",
        "nemotron-3-ultra-550b-a55b.yaml",
        "nemotron-3-nano-omni-30b-a3b-reasoning.yaml",
        "glm-5-3-flash.yaml",
        "nemotron-3-5-super-vl-120b-a12b.yaml",
        "minimax-m3-1-flash.yaml",
        "nemotron-3-5-lightning-30b-a3b.yaml",
        "nemotron-3-5-bolt-e4b.yaml",
        "laguna-xs-2-1.yaml",
        "step-5-preview.yaml",
        "inkling-2-mini.yaml",
    }
    for name, data in yamls.items():
        if name not in new_files:
            continue
        thinking_rules = [r for r in data["parameter_rules"] if r["name"] == "thinking"]
        if name in verified_files:
            assert len(thinking_rules) == 1, name
            assert thinking_rules[0]["type"] == "boolean", name
            assert thinking_rules[0]["default"] is True, name
        else:
            assert thinking_rules == [], name


def test_legacy_models_marked_deprecated_new_models_not():
    for subdir in ("llm", "text_embedding", "rerank"):
        for name, data in _load_yamls(subdir).items():
            if name in {
                "kimi-k3-1-pro.yaml",
                "qwen4-35b-a3b.yaml",
                "nemotron-3-ultra-550b-a55b.yaml",
                "nemotron-3-nano-omni-30b-a3b-reasoning.yaml",
                "glm-5-3-flash.yaml",
                "nemotron-3-5-super-vl-120b-a12b.yaml",
                "minimax-m3-1-flash.yaml",
                "nemotron-3-5-lightning-30b-a3b.yaml",
                "nemotron-3-5-bolt-e4b.yaml",
                "laguna-xs-2-1.yaml",
                "step-5-preview.yaml",
                "inkling-2-mini.yaml",
                "arctic-embed-l.yaml",
                "llama-3-2-nv-rerankqa-1b-v2.yaml",
                "llama-nemotron-rerank-1b-v2.yaml",
            }:
                assert data.get("deprecated") is not True, name
            else:
                assert data.get("deprecated") is True, name


def test_llm_invoke_sends_tools_and_parses_tool_calls():
    import json

    from dify_plugin.entities.model.message import PromptMessageTool, UserPromptMessage

    llm = NVIDIALargeLanguageModel([])
    payload = {
        "id": "chatcmpl-1",
        "object": "chat.completion",
        "model": "qwen/qwen4-35b-a3b",
        "choices": [
            {
                "index": 0,
                "message": {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "call-1",
                            "type": "function",
                            "function": {"name": "get_weather", "arguments": "{}"},
                        }
                    ],
                },
                "finish_reason": "tool_calls",
            }
        ],
        "usage": {"prompt_tokens": 3, "completion_tokens": 1, "total_tokens": 4},
    }
    catalog = FakeResponse(200, catalog_payload("qwen/qwen4-35b-a3b"))
    with (
        patch("requests.get", return_value=catalog),
        patch("requests.post", return_value=FakeResponse(200, payload)) as post,
    ):
        result = llm._invoke(
            model="qwen/qwen4-35b-a3b",
            credentials={"api_key": "nvapi-good"},
            prompt_messages=[UserPromptMessage(content="weather?")],
            model_parameters={},
            tools=[
                PromptMessageTool(
                    name="get_weather",
                    description="Get weather",
                    parameters={"type": "object", "properties": {}},
                )
            ],
            stream=False,
        )
    sent = json.loads(post.call_args.kwargs["data"])
    assert sent["tools"] and sent["tools"][0]["function"]["name"] == "get_weather"
    assert sent["tool_choice"] == "auto"
    assert result.message.tool_calls[0].function.name == "get_weather"


def _simple_completion_payload():
    return {
        "id": "chatcmpl-1",
        "object": "chat.completion",
        "model": "m",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": "ok"},
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
    }


def test_llm_invoke_thinking_off_injects_chat_template_kwargs():
    import json

    from dify_plugin.entities.model.message import UserPromptMessage

    llm = NVIDIALargeLanguageModel([])
    catalog = FakeResponse(200, catalog_payload("m"))
    with (
        patch("requests.get", return_value=catalog),
        patch(
            "requests.post",
            return_value=FakeResponse(200, _simple_completion_payload()),
        ) as post,
    ):
        llm._invoke(
            model="m",
            credentials={"api_key": "nvapi-good"},
            prompt_messages=[UserPromptMessage(content="hi")],
            model_parameters={"thinking": False},
            stream=False,
        )
    sent = json.loads(post.call_args.kwargs["data"])
    assert sent["chat_template_kwargs"]["enable_thinking"] is False
    assert "thinking" not in sent


def test_llm_invoke_thinking_on_sends_no_template_kwargs():
    import json

    from dify_plugin.entities.model.message import UserPromptMessage

    llm = NVIDIALargeLanguageModel([])
    catalog = FakeResponse(200, catalog_payload("m"))
    with (
        patch("requests.get", return_value=catalog),
        patch(
            "requests.post",
            return_value=FakeResponse(200, _simple_completion_payload()),
        ) as post,
    ):
        llm._invoke(
            model="m",
            credentials={"api_key": "nvapi-good"},
            prompt_messages=[UserPromptMessage(content="hi")],
            model_parameters={"thinking": True},
            stream=False,
        )
    sent = json.loads(post.call_args.kwargs["data"])
    assert "chat_template_kwargs" not in sent
    assert "thinking" not in sent


def test_llm_invoke_forwards_reasoning_effort_none():
    # Models like Inkling 2 Mini expose reasoning_effort natively; the
    # SDK adapter forwards model_parameters verbatim, so the "none"
    # minimum-effort preset reaches the API. (Per NVIDIA's model card,
    # minimum effort may not fully suppress reasoning output.)
    import json

    from dify_plugin.entities.model.message import UserPromptMessage

    llm = NVIDIALargeLanguageModel([])
    catalog = FakeResponse(200, catalog_payload("m"))
    with (
        patch("requests.get", return_value=catalog),
        patch(
            "requests.post",
            return_value=FakeResponse(200, _simple_completion_payload()),
        ) as post,
    ):
        llm._invoke(
            model="thinkingmachines/inkling-2-mini",
            credentials={"api_key": "nvapi-good"},
            prompt_messages=[UserPromptMessage(content="hi")],
            model_parameters={"reasoning_effort": "none"},
            stream=False,
        )
    sent = json.loads(post.call_args.kwargs["data"])
    assert sent["reasoning_effort"] == "none"
    assert "chat_template_kwargs" not in sent


def test_llm_public_invoke_forwards_declared_reasoning_effort_none():
    # Public invoke filters parameters against the model's declared
    # rules; with the reasoning_effort rule declared (as in the shipped
    # inkling YAML), "none" must reach the API payload.
    import json
    from decimal import Decimal

    from dify_plugin.entities import I18nObject
    from dify_plugin.entities.model import (
        FetchFrom,
        ModelType,
        ParameterRule,
        PriceConfig,
    )
    from dify_plugin.entities.model.message import UserPromptMessage

    entity = AIModelEntity(
        model="thinkingmachines/inkling-2-mini",
        label=I18nObject(en_us="thinkingmachines/inkling-2-mini"),
        model_type=ModelType.LLM,
        fetch_from=FetchFrom.PREDEFINED_MODEL,
        features=[ModelFeature.AGENT_THOUGHT],
        model_properties={
            ModelPropertyKey.CONTEXT_SIZE: 1048576,
            ModelPropertyKey.MODE: "chat",
        },
        parameter_rules=[
            ParameterRule(
                name="reasoning_effort",
                label=I18nObject(en_us="Reasoning Effort"),
                type=ParameterType.STRING,
                required=False,
                options=[
                    "none",
                    "minimal",
                    "low",
                    "medium",
                    "high",
                    "xhigh",
                    "max",
                ],
            )
        ],
        pricing=PriceConfig(
            input=Decimal(0), output=Decimal(0), unit=Decimal(0), currency="USD"
        ),
    )
    llm = NVIDIALargeLanguageModel([entity])
    catalog = FakeResponse(200, catalog_payload("thinkingmachines/inkling-2-mini"))
    with (
        patch("requests.get", return_value=catalog),
        patch(
            "requests.post",
            return_value=FakeResponse(200, _simple_completion_payload()),
        ) as post,
    ):
        list(
            llm.invoke(
                "thinkingmachines/inkling-2-mini",
                {"api_key": "nvapi-good", "mode": "chat"},
                [UserPromptMessage(content="hi")],
                {"reasoning_effort": "none"},
                stream=False,
            )
        )
    sent = json.loads(post.call_args.kwargs["data"])
    assert sent["reasoning_effort"] == "none"


def test_llm_public_invoke_filters_thinking_for_unverified_model():
    # The SDK public invoke filters model_parameters against declared
    # rules, so a stale thinking=False for a model without the toggle
    # never reaches _invoke translation or the wire.
    import json

    from dify_plugin.entities.model.message import UserPromptMessage

    llm = NVIDIALargeLanguageModel([])
    catalog = FakeResponse(200, catalog_payload("m"))
    with (
        patch("requests.get", return_value=catalog),
        patch(
            "requests.post",
            return_value=FakeResponse(200, _simple_completion_payload()),
        ) as post,
    ):
        # SDK public invoke is a generator: consume it to execute.
        list(
            llm.invoke(
                "m",
                {"api_key": "nvapi-good", "mode": "chat"},
                [UserPromptMessage(content="hi")],
                {"thinking": False, "temperature": 0.5},
                stream=False,
            )
        )
    sent = json.loads(post.call_args.kwargs["data"])
    assert "chat_template_kwargs" not in sent
    assert "thinking" not in sent
    assert sent["temperature"] == 0.5


def test_llm_customizable_schema_clears_defaults_and_gates_thinking_toggle():
    llm = NVIDIALargeLanguageModel([])
    with patch("models.llm.llm.fetch_catalog", return_value=None):
        entity = llm.get_customizable_model_schema(
            "m", {"context_size": "8192", "mode": "chat"}
        )
        verified_entity = llm.get_customizable_model_schema(
            "nvidia/nemotron-3-ultra-550b-a55b", {"mode": "chat"}
        )
    rules = {rule.name: rule for rule in entity.parameter_rules}
    for name in (
        "temperature",
        "top_p",
        "frequency_penalty",
        "presence_penalty",
        "max_tokens",
    ):
        assert rules[name].default is None, name
    # Unverified model: no Thinking toggle is exposed.
    assert "thinking" not in rules
    # Verified model: toggle present with boolean type, default on.
    verified_rules = {rule.name: rule for rule in verified_entity.parameter_rules}
    assert verified_rules["thinking"].type == ParameterType.BOOLEAN
    assert verified_rules["thinking"].default is True


def test_llm_validate_rejects_cleartext_public_endpoint():
    llm = NVIDIALargeLanguageModel([])
    with pytest.raises(CredentialsValidateFailedError, match="cleartext"):
        llm.validate_credentials(
            "qwen/qwen4-35b-a3b",
            {
                "api_key": "nvapi-good",
                "endpoint_url": "http://integrate.api.nvidia.com/v1",
            },
        )


def test_embedding_validate_override_endpoint_soft_for_unlisted_model():
    model = NvidiaTextEmbeddingModel([])
    catalog = FakeResponse(200, catalog_payload("qwen/qwen4-35b-a3b"))
    ok = _embedding_response([[1.0]], usage=1)
    with (
        patch("requests.get", return_value=catalog),
        patch("requests.post", return_value=ok),
    ):
        model.validate_credentials(
            "acme/embed-x",
            {
                "api_key": "nvapi-good",
                "embedding_endpoint_url": "http://localhost:9999/embeddings",
            },
        )


def test_provider_validate_continues_after_403():
    catalog = FakeResponse(
        200, catalog_payload("qwen/qwen4-35b-a3b", "moonshotai/kimi-k3.1-pro")
    )
    forbidden = FakeResponse(403, {}, "not entitled")
    ok = FakeResponse(200, {"object": "chat.completion"})
    with (
        patch("requests.get", return_value=catalog),
        patch("requests.post", side_effect=[forbidden, forbidden, ok]) as post,
    ):
        _provider().validate_provider_credentials({"api_key": "nvapi-good"})
    # embeddings probe (403 inconclusive) + chat 403 + chat 200
    assert post.call_count == 3


def test_llm_schema_no_tool_features_when_catalog_silent():
    llm = NVIDIALargeLanguageModel([])
    with patch("models.llm.llm.fetch_catalog", return_value={"m": {}}):
        entity = llm.get_customizable_model_schema("m", {})
    for feature in (
        ModelFeature.TOOL_CALL,
        ModelFeature.MULTI_TOOL_CALL,
        ModelFeature.STREAM_TOOL_CALL,
    ):
        assert feature not in (entity.features or [])


def test_fetch_catalog_never_sends_key_over_cleartext_public_host():
    for endpoint in (
        "http://integrate.api.nvidia.com/v1",
        "http://integrate.api.nvidia.com./v1",
    ):
        with patch(
            "requests.get", return_value=FakeResponse(200, catalog_payload("m"))
        ) as get:
            fetch_catalog(api_key="nvapi-secret", endpoint_url=endpoint)
        assert "Authorization" not in get.call_args.kwargs["headers"]


def test_llm_completion_mode_does_not_send_tools():
    import json

    from dify_plugin.entities.model.message import PromptMessageTool, UserPromptMessage

    llm = NVIDIALargeLanguageModel([])
    payload = {
        "id": "cmpl-1",
        "object": "text_completion",
        "model": "qwen/qwen4-35b-a3b",
        "choices": [{"index": 0, "text": "ok", "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
    }
    catalog = FakeResponse(200, catalog_payload("qwen/qwen4-35b-a3b"))
    with (
        patch("requests.get", return_value=catalog),
        patch("requests.post", return_value=FakeResponse(200, payload)) as post,
    ):
        llm._invoke(
            model="qwen/qwen4-35b-a3b",
            credentials={"api_key": "nvapi-good", "mode": "completion"},
            prompt_messages=[UserPromptMessage(content="hi")],
            model_parameters={},
            tools=[
                PromptMessageTool(
                    name="get_weather",
                    description="Get weather",
                    parameters={"type": "object", "properties": {}},
                )
            ],
            stream=False,
        )
    sent = json.loads(post.call_args.kwargs["data"])
    assert "tools" not in sent
    assert "tool_choice" not in sent
    assert post.call_args.args[0].endswith("/v1/completions")


def test_llm_schema_completion_mode_suppresses_tool_features():
    llm = NVIDIALargeLanguageModel([])
    entry = {"supports_tools": True, "supports_structured_output": True}
    with patch("models.llm.llm.fetch_catalog", return_value={"m": entry}):
        entity = llm.get_customizable_model_schema("m", {"mode": "completion"})
    for feature in (
        ModelFeature.TOOL_CALL,
        ModelFeature.MULTI_TOOL_CALL,
        ModelFeature.STREAM_TOOL_CALL,
    ):
        assert feature not in (entity.features or [])
    assert ModelFeature.STRUCTURED_OUTPUT in entity.features


def test_positions_reference_new_models_first():
    positions = yaml.safe_load((PLUGIN_ROOT / "models/llm/_position.yaml").read_text())
    assert positions[0] == "moonshotai/kimi-k3.1-pro"
    rerank_positions = yaml.safe_load(
        (PLUGIN_ROOT / "models/rerank/_position.yaml").read_text()
    )
    assert "nvidia/llama-3.2-nv-rerankqa-1b-v2" in rerank_positions
