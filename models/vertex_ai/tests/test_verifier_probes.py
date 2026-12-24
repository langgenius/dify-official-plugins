"""Independent offline probes for the vertex_ai change set."""

import json
import tomllib
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import yaml
from anthropic.types import Message, TextBlock, Usage
from dify_plugin.entities.model.message import AssistantPromptMessage, UserPromptMessage
from dify_plugin.errors.model import (
    InvokeAuthorizationError,
    InvokeError,
    InvokeRateLimitError,
    InvokeServerUnavailableError,
)
from google.genai import errors as genai_errors
from google.genai import types

import models.llm.llm as llm_module
from models.llm._muse_responses import RESPONSES_OUTPUT_KEY, build_input_items
from models.llm.llm import VertexAiLargeLanguageModel
from models.text_embedding.text_embedding import VertexAiTextEmbeddingModel


PLUGIN_ROOT = Path(__file__).parents[1]
CREDS = {"vertex_project_id": "offline-project", "vertex_location": "us-central1"}


def _image_resolver(_content):
    return "data:image/png;base64,ZmFrZQ=="


def test_validate_gemini_credentials_consumes_nonstream_ping(monkeypatch):
    client = SimpleNamespace(
        models=SimpleNamespace(
            generate_content=Mock(return_value=object()),
            generate_content_stream=Mock(return_value=iter(())),
        )
    )
    monkeypatch.setattr(llm_module.genai, "Client", Mock(return_value=client))
    model = VertexAiLargeLanguageModel([])
    monkeypatch.setattr(model, "_handle_generate_response", lambda *args: "handled")

    model.validate_credentials("gemini-3.5-flash-lite", CREDS)

    client.models.generate_content.assert_called_once()
    client.models.generate_content_stream.assert_not_called()
    assert client.models.generate_content.call_args.kwargs["contents"] == [
        {"role": "user", "parts": [{"text": "ping"}]}
    ]


def test_validate_claude_credentials_consumes_nonstream_ping(monkeypatch):
    calls = []
    response = Message(
        id="msg_offline",
        type="message",
        role="assistant",
        model="claude-sonnet-4-5",
        content=[TextBlock(type="text", text="ok")],
        stop_reason="end_turn",
        stop_sequence=None,
        usage=Usage(input_tokens=1, output_tokens=1),
    )

    class FakeMessages:
        @contextmanager
        def stream(self, **kwargs):
            calls.append(kwargs)
            yield SimpleNamespace(get_final_message=lambda: response)

    class FakeAnthropicVertex:
        def __init__(self, **kwargs):
            self.messages = FakeMessages()

    monkeypatch.setattr(llm_module, "AnthropicVertex", FakeAnthropicVertex)
    model = VertexAiLargeLanguageModel([])
    monkeypatch.setattr(model, "_handle_claude_response", lambda *args: "handled")

    model.validate_credentials("claude-sonnet-4-5", CREDS)

    assert len(calls) == 1
    assert calls[0]["messages"] == [{"role": "user", "content": "ping"}]
    assert calls[0]["model"] == "claude-sonnet-4-5"


def test_validate_mistral_credentials_consumes_nonstream_ping(monkeypatch):
    chat = SimpleNamespace(
        complete=Mock(return_value=object()),
        stream=Mock(return_value=iter(())),
    )
    client = SimpleNamespace(chat=chat)
    monkeypatch.setattr(llm_module, "MistralGCP", Mock(return_value=client))
    model = VertexAiLargeLanguageModel([])
    monkeypatch.setattr(model, "_handle_mistral_response", lambda *args: "handled")

    model.validate_credentials("mistral-medium-3", CREDS)

    chat.complete.assert_called_once()
    chat.stream.assert_not_called()
    assert chat.complete.call_args.kwargs["messages"] == [
        {"role": "user", "content": "ping"}
    ]


class _FakeSSEResponse:
    def __init__(self, lines=()):
        self.status_code = 200
        self.lines = list(lines)
        self.closed = False

    def iter_lines(self, decode_unicode=True):
        return iter(self.lines)

    def close(self):
        self.closed = True


def _muse_llm(monkeypatch, response):
    model = VertexAiLargeLanguageModel([])
    model._get_access_token = lambda _credentials: "offline-token"
    monkeypatch.setattr(llm_module.requests, "post", Mock(return_value=response))
    return model


def test_empty_muse_sse_stream_raises_and_closes_response(monkeypatch):
    response = _FakeSSEResponse()
    model = _muse_llm(monkeypatch, response)

    with pytest.raises(InvokeServerUnavailableError, match="without a response"):
        list(
            model._generate_muse_responses(
                "muse-spark-1.3",
                CREDS,
                [UserPromptMessage(content="hello")],
                {},
                stream=True,
            )
        )

    assert response.closed


def test_muse_response_failed_after_delta_raises_typed_error_and_closes(monkeypatch):
    events = [
        {"type": "response.output_text.delta", "delta": "partial"},
        {
            "type": "response.failed",
            "response": {
                "status": "failed",
                "error": {"code": "rate_limit_exceeded", "message": "temporary limit"},
            },
        },
    ]
    lines = [line for event in events for line in (f"data: {json.dumps(event)}", "")]
    response = _FakeSSEResponse(lines)
    model = _muse_llm(monkeypatch, response)
    chunks = model._generate_muse_responses(
        "muse-spark-1.3",
        CREDS,
        [UserPromptMessage(content="hello")],
        {},
        stream=True,
    )

    first = next(chunks)
    assert first.delta.message.content == "partial"
    with pytest.raises(InvokeRateLimitError, match="temporary limit"):
        next(chunks)
    assert response.closed


def _capture_generate_config(monkeypatch, model_name, parameters):
    client = SimpleNamespace(
        models=SimpleNamespace(
            generate_content=Mock(return_value="response"),
            generate_content_stream=Mock(return_value=iter(())),
        )
    )
    monkeypatch.setattr(llm_module.genai, "Client", Mock(return_value=client))
    model = VertexAiLargeLanguageModel([])
    monkeypatch.setattr(model, "_handle_generate_response", lambda *args: "handled")
    # Helium fails closed outside global/us; probe it from us.
    creds = {**CREDS, "vertex_location": "us"} if model_name == "gemini-helium" else CREDS
    model._generate(
        model_name,
        creds,
        [UserPromptMessage(content="ping")],
        parameters,
        stream=False,
    )
    return client.models.generate_content.call_args.kwargs["config"]


def test_gemini_4_thinking_budget_is_not_forwarded(monkeypatch):
    original_config = types.GenerateContentConfig
    original_thinking_config = types.ThinkingConfig
    config_constructor = Mock(wraps=original_config)
    thinking_constructor = Mock(wraps=original_thinking_config)
    monkeypatch.setattr(llm_module.types, "GenerateContentConfig", config_constructor)
    monkeypatch.setattr(llm_module.types, "ThinkingConfig", thinking_constructor)

    config = _capture_generate_config(
        monkeypatch,
        "gemini-4-carbon",
        {"thinking_budget": 4096, "thinking_level": "High", "include_thoughts": True},
    )

    assert "thinking_budget" not in config_constructor.call_args.kwargs
    assert all(
        "thinking_budget" not in call.kwargs
        for call in thinking_constructor.call_args_list
    )
    assert config.thinking_config.thinking_budget is None


@pytest.mark.parametrize(
    ("model_name", "should_set_xhigh"),
    [("gemini-4-neon", True), ("gemini-4-carbon", False), ("gemini-helium", True)],
)
def test_xhigh_wire_override_is_limited_to_supported_gemini4_models(
    monkeypatch, model_name, should_set_xhigh
):
    config = _capture_generate_config(
        monkeypatch,
        model_name,
        {"thinking_level": "Xhigh", "include_thoughts": True},
    )

    extra_body = getattr(config.http_options, "extra_body", None)
    if should_set_xhigh:
        assert extra_body == {
            "generationConfig": {"thinkingConfig": {"thinkingLevel": "XHIGH"}}
        }
    else:
        assert not extra_body
        assert config.thinking_config.thinking_level is None


def test_nanobanana_21_keeps_thinking_and_pro_image_drops_it(monkeypatch):
    thinking_params = {"thinking_level": "Medium", "include_thoughts": True}
    banana_config = _capture_generate_config(
        monkeypatch, "gemini-nano-banana-2.1", thinking_params
    )
    pro_image_config = _capture_generate_config(
        monkeypatch, "gemini-3-pro-image", thinking_params
    )

    assert banana_config.thinking_config.thinking_level == types.ThinkingLevel.MEDIUM
    assert banana_config.thinking_config.include_thoughts is True
    # Pro Image always thinks at HIGH server-side: the level is dropped but
    # include_thoughts (which omits intermediate thought parts) is honored.
    assert pro_image_config.thinking_config is not None
    assert pro_image_config.thinking_config.thinking_level is None
    assert pro_image_config.thinking_config.include_thoughts is True


class _EmbeddingClient:
    def __init__(self, short_on_call=None):
        self.calls = []
        self.short_on_call = short_on_call

    def embed_content(self, *, model, contents, config):
        batch = list(contents) if not isinstance(contents, str) else [contents]
        self.calls.append(batch)
        vectors = [
            SimpleNamespace(values=[float(int(text.rsplit(" ", 1)[-1]))])
            for text in batch
        ]
        if len(self.calls) == self.short_on_call:
            vectors = vectors[:-1]
        return SimpleNamespace(
            embeddings=vectors,
            metadata=SimpleNamespace(billable_character_count=0),
        )


def test_embedding_batches_preserve_text_to_vector_alignment():
    client = _EmbeddingClient()
    texts = [f"text {index}" for index in range(28)]

    embeddings, _ = VertexAiTextEmbeddingModel([])._embedding_invoke(
        client=SimpleNamespace(models=client),
        model="text-embedding-005",
        texts=texts,
    )

    assert [len(batch) for batch in client.calls] == [25, 3]
    assert embeddings == [[float(index)] for index in range(28)]


def test_embedding_misaligned_batch_raises_instead_of_shifting_results():
    client = _EmbeddingClient(short_on_call=2)
    texts = [f"text {index}" for index in range(26)]

    with pytest.raises(InvokeError, match="returned 0 embeddings for 1 texts"):
        VertexAiTextEmbeddingModel([])._embedding_invoke(
            client=SimpleNamespace(models=client),
            model="text-embedding-005",
            texts=texts,
        )


def test_embedding_genai_server_error_is_mapped():
    error = genai_errors.APIError(503, {"error": {"message": "offline service error"}})

    mapped = VertexAiTextEmbeddingModel([])._transform_invoke_error(error)

    assert isinstance(mapped, InvokeServerUnavailableError)


class _FakeMistralStatusError(Exception):
    __module__ = "mistralai.gcp.errors"

    def __init__(self, status_code):
        self.status_code = status_code
        super().__init__(f"HTTP {status_code}")


@pytest.mark.parametrize(
    ("status_code", "expected_error"),
    [
        (429, InvokeRateLimitError),
        (403, InvokeAuthorizationError),
        (503, InvokeServerUnavailableError),
    ],
)
def test_mistral_status_errors_are_classified(status_code, expected_error):
    error = _FakeMistralStatusError(status_code)

    mapped = VertexAiLargeLanguageModel([])._transform_invoke_error(error)

    assert isinstance(mapped, expected_error)


def test_opaque_body_output_round_trips_through_input_item_builder():
    stored_output = [
        {
            "type": "reasoning",
            "id": "rs_offline",
            "encrypted_content": "fake-ciphertext",
            "summary": [{"type": "summary_text", "text": "private summary"}],
        },
        {
            "type": "message",
            "content": [{"type": "output_text", "text": "answer"}],
        },
    ]
    message = AssistantPromptMessage(
        content="<think>\n\nprivate summary\n\n</think>answer",
        opaque_body={RESPONSES_OUTPUT_KEY: stored_output},
    )

    items = build_input_items([message], _image_resolver)

    assert items == stored_output
    assert items is not stored_output
    items[0]["encrypted_content"] = "changed-copy"
    assert stored_output[0]["encrypted_content"] == "fake-ciphertext"


NEW_LLM_MODELS = [
    "gemini-3-pro-image",
    "gemini-3.1-flash-lite-image",
    "gemini-4-carbon",
    "gemini-4-hydrogen",
    "gemini-4-neon",
    "gemini-helium",
    "gemini-nano-banana-2.1",
    "gemini-nano-banana-3",
    "muse-ember-1.0",
    "muse-ember-1.1",
    "muse-spark-1.3",
    "muse-wonder-1.0",
]


@pytest.mark.parametrize("model_name", NEW_LLM_MODELS)
def test_new_llm_yaml_parses_and_has_required_schema(model_name):
    path = PLUGIN_ROOT / "models" / "llm" / f"{model_name}.yaml"
    schema = yaml.safe_load(path.read_text())

    assert isinstance(schema, dict)
    assert schema["model"] == model_name
    assert schema["model_type"] == "llm"
    assert isinstance(schema["label"], dict) and schema["label"]
    assert isinstance(schema["features"], list)
    assert isinstance(schema["model_properties"], dict) and schema["model_properties"]
    assert isinstance(schema["parameter_rules"], list)
    assert isinstance(schema["pricing"], dict) and schema["pricing"]


def test_new_embedding_yaml_parses_and_has_required_schema():
    path = PLUGIN_ROOT / "models" / "text_embedding" / "gemini-embedding-001.yaml"
    schema = yaml.safe_load(path.read_text())

    assert isinstance(schema, dict)
    assert schema["model"] == "gemini-embedding-001"
    assert schema["model_type"] == "text-embedding"
    assert isinstance(schema["model_properties"], dict) and schema["model_properties"]
    assert isinstance(schema["pricing"], dict) and schema["pricing"]


def test_uv_lock_metadata_and_google_genai_pin_match_declared_floor():
    lock = tomllib.loads((PLUGIN_ROOT / "uv.lock").read_text())
    packages = lock["package"]
    project = next(package for package in packages if package["name"] == "vertex-ai")
    genai_requirement = next(
        item
        for item in project["metadata"]["requires-dist"]
        if item["name"] == "google-genai"
    )
    genai_package = next(
        package for package in packages if package["name"] == "google-genai"
    )

    assert genai_requirement["specifier"] == ">=2.34.0"
    assert tuple(map(int, genai_package["version"].split(".")[:2])) >= (2, 34)
