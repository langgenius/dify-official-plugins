"""Wave A regression tests: credential validation, error mapping, message
conversion, blocked responses, think-tag closing, embedding batching."""

import base64
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from anthropic.types import Message, TextBlock, Usage
from dify_plugin.entities.model.message import (
    AssistantPromptMessage,
    DocumentPromptMessageContent,
    ImagePromptMessageContent,
    TextPromptMessageContent,
    ToolPromptMessage,
    UserPromptMessage,
)
from dify_plugin.errors.model import (
    CredentialsValidateFailedError,
    InvokeAuthorizationError,
    InvokeBadRequestError,
    InvokeError,
    InvokeRateLimitError,
    InvokeServerUnavailableError,
)
from google.genai import errors as genai_errors
from google.genai import types

import models.llm.llm as llm_module
from models.common import decode_service_account_info
from models.llm.llm import VertexAiLargeLanguageModel
from models.text_embedding.text_embedding import VertexAiTextEmbeddingModel

CREDS = {"vertex_project_id": "test-project", "vertex_location": "us-central1"}


def _llm():
    return VertexAiLargeLanguageModel([])


# ---- credential validation actually calls the backend, per family ----


def test_validate_credentials_gemini_calls_generate_content(monkeypatch):
    calls = {}

    def fake_generate_content(**kwargs):
        calls["contents"] = kwargs["contents"]
        return SimpleNamespace(
            candidates=[
                SimpleNamespace(
                    content=SimpleNamespace(parts=[types.Part(text="ok")]),
                    finish_reason=types.FinishReason.STOP,
                )
            ],
            usage_metadata=types.GenerateContentResponseUsageMetadata(
                prompt_token_count=1, candidates_token_count=1
            ),
            prompt_feedback=None,
        )

    client = SimpleNamespace(models=SimpleNamespace(generate_content=Mock(side_effect=fake_generate_content)))
    monkeypatch.setattr(llm_module.genai, "Client", Mock(return_value=client))

    _llm().validate_credentials("gemini-2.5-flash", CREDS)
    # The ping must reach the API with real user content (regression: the old
    # code passed a lazy stream generator nobody consumed, with empty contents).
    assert calls["contents"] == [{"role": "user", "parts": [{"text": "ping"}]}]


def test_validate_credentials_claude_uses_anthropic_backend(monkeypatch):
    seen = {}

    class FakeMessages:
        @contextmanager
        def stream(self, **kwargs):
            seen.update(kwargs)
            message = Message(
                id="msg_test",
                type="message",
                role="assistant",
                model=kwargs["model"],
                content=[TextBlock(type="text", text="ok")],
                stop_reason="end_turn",
                stop_sequence=None,
                usage=Usage(input_tokens=1, output_tokens=1),
            )
            yield SimpleNamespace(get_final_message=lambda: message)

    class FakeAnthropicVertex:
        def __init__(self, region, project_id, access_token=None):
            self.region = region
            self.messages = FakeMessages()

    monkeypatch.setattr(llm_module, "AnthropicVertex", FakeAnthropicVertex)
    _llm().validate_credentials("claude-sonnet-4-5", CREDS)
    assert seen["model"] == "claude-sonnet-4-5"
    assert seen["messages"] == [{"role": "user", "content": "ping"}]


def test_validate_credentials_failure_is_wrapped(monkeypatch):
    monkeypatch.setattr(llm_module.genai, "Client", Mock(side_effect=RuntimeError("boom")))
    with pytest.raises(CredentialsValidateFailedError):
        _llm().validate_credentials("gemini-2.5-flash", CREDS)


# ---- genai error mapping ----


@pytest.mark.parametrize(
    "code,expected",
    [
        (429, InvokeRateLimitError),
        (401, InvokeAuthorizationError),
        (403, InvokeAuthorizationError),
        (500, InvokeServerUnavailableError),
        (400, InvokeBadRequestError),
    ],
)
def test_genai_api_error_mapping(code, expected):
    error = genai_errors.APIError(code, {"error": {"message": f"err {code}"}})
    result = _llm()._transform_invoke_error(error)
    assert isinstance(result, expected)


def test_invalid_service_account_key_is_bad_request():
    bad = base64.b64encode(b"not-json").decode()
    with pytest.raises(InvokeBadRequestError, match="Invalid service account key"):
        decode_service_account_info({"vertex_service_account_key": bad})
    assert decode_service_account_info({}) is None


# ---- message conversion (Gemini path) ----


def test_assistant_text_preserved_with_tool_calls():
    llm = _llm()
    message = AssistantPromptMessage(
        content="Let me check.",
        tool_calls=[
            AssistantPromptMessage.ToolCall(
                id="call_1",
                type="function",
                function=AssistantPromptMessage.ToolCall.ToolCallFunction(
                    name="get_weather", arguments='{"city": "Lisbon"}'
                ),
            )
        ],
    )
    content = llm._format_message_to_genai_content(message)
    assert content["parts"][0] == {"text": "Let me check."}
    assert content["parts"][1]["function_call"]["name"] == "get_weather"
    assert content["parts"][1]["function_call"]["args"] == {"city": "Lisbon"}


def test_assistant_list_content_image_parts():
    llm = _llm()
    message = AssistantPromptMessage(
        content=[
            TextPromptMessageContent(data="here"),
            ImagePromptMessageContent(
                format="png", base64_data="AAAA", mime_type="image/png", detail="high"
            ),
        ]
    )
    content = llm._format_message_to_genai_content(message)
    assert content["parts"] == [
        {"text": "here"},
        {"inline_data": {"mime_type": "image/png", "data": "AAAA"}},
    ]


def test_tool_message_list_content_joined():
    llm = _llm()
    message = ToolPromptMessage(
        content=[TextPromptMessageContent(data="sunny")],
        tool_call_id="call_1",
        name="get_weather",
    )
    content = llm._format_message_to_genai_content(message)
    assert content["role"] == "function"
    assert content["parts"][0]["function_response"]["response"] == {"response": "sunny"}


def test_url_attachment_is_fetched(monkeypatch):
    monkeypatch.setattr(llm_module, "_fetch_attachment", Mock(return_value=b"\x89PNG"))
    llm = _llm()
    message = UserPromptMessage(
        content=[ImagePromptMessageContent(url="https://files.example/cat.png", format="png", mime_type="image/png")]
    )
    content = llm._format_message_to_genai_content(message)
    inline = content["parts"][0]["inline_data"]
    assert inline["mime_type"] == "image/png"
    assert inline["data"] == base64.b64encode(b"\x89PNG").decode()


def test_data_url_attachment_parsed():
    llm = _llm()
    encoded = base64.b64encode(b"hello").decode()
    message = UserPromptMessage(
        content=[
            DocumentPromptMessageContent(
                url=f"data:text/plain;base64,{encoded}", mime_type="text/plain", filename="a.txt", format="txt"
            )
        ]
    )
    content = llm._format_message_to_genai_content(message)
    assert content["parts"][0]["inline_data"] == {"mime_type": "text/plain", "data": encoded}


# ---- mistral conversion ----


def test_mistral_document_block_not_silently_dropped():
    llm = _llm()
    message = UserPromptMessage(
        content=[
            DocumentPromptMessageContent(
                base64_data="AAAA", mime_type="application/pdf", filename="a.pdf", format="pdf"
            )
        ]
    )
    with pytest.raises(InvokeBadRequestError, match="does not support"):
        llm._convert_mistral_prompt_message_to_dict(message)


def test_mistral_tool_list_content_joined():
    llm = _llm()
    message = ToolPromptMessage(
        content=[TextPromptMessageContent(data="result")],
        tool_call_id="c1",
        name="f",
    )
    converted = llm._convert_mistral_prompt_message_to_dict(message)
    assert converted == {"role": "tool", "content": "result", "tool_call_id": "c1", "name": "f"}


# ---- think closing + blocked responses (non-stream) ----


def _response(parts, finish_reason=types.FinishReason.STOP):
    return types.GenerateContentResponse(
        candidates=[
            types.Candidate(
                content=types.Content(role="model", parts=parts),
                finish_reason=finish_reason,
            )
        ],
        usage_metadata=types.GenerateContentResponseUsageMetadata(
            prompt_token_count=3, candidates_token_count=2
        ),
    )


def test_nonstream_think_closed_on_false_part():
    llm = _llm()
    response = _response(
        [
            types.Part(text="reasoning", thought=True),
            types.Part(text="answer", thought=False),
        ]
    )
    result = llm._handle_generate_response("gemini-2.5-flash", CREDS, response, [UserPromptMessage(content="hi")])
    assert result.message.content == "<think>\n\nreasoning\n\n</think>answer"


def test_nonstream_think_closed_before_tool_call():
    llm = _llm()
    response = _response(
        [
            types.Part(text="reasoning", thought=True),
            types.Part(
                function_call=types.FunctionCall(name="get_weather", args={"city": "Porto"}),
                thought_signature="c2ln",
            ),
        ],
        finish_reason=types.FinishReason.STOP,
    )
    result = llm._handle_generate_response("gemini-2.5-flash", CREDS, response, [UserPromptMessage(content="hi")])
    assert result.message.content.startswith("<think>\n\nreasoning\n\n</think>")
    assert result.message.tool_calls[0].function.name == "get_weather"


def test_nonstream_blocked_prompt_raises():
    response = types.GenerateContentResponse(
        candidates=[],
        prompt_feedback=types.GenerateContentResponsePromptFeedback(
            block_reason=types.BlockedReason.SAFETY,
            safety_ratings=[],
        ),
    )
    with pytest.raises(InvokeBadRequestError, match="blocked"):
        _llm()._handle_generate_response("gemini-2.5-flash", CREDS, response, [UserPromptMessage(content="hi")])


# ---- stream terminal fallback + blocked stream ----


def test_stream_without_finish_reason_still_terminates():
    llm = _llm()
    chunks = [
        _response([types.Part(text="partial")], finish_reason=None),
    ]
    out = list(
        llm._handle_generate_stream_response(
            "gemini-2.5-flash", CREDS, iter(chunks), [UserPromptMessage(content="hi")], "", Mock()
        )
    )
    assert out[0].delta.message.content == "partial"
    assert out[-1].delta.usage is not None
    assert out[-1].delta.finish_reason is None


def test_stream_blocked_prompt_raises():
    blocked = types.GenerateContentResponse(
        candidates=[],
        prompt_feedback=types.GenerateContentResponsePromptFeedback(
            block_reason=types.BlockedReason.BLOCKLIST,
            safety_ratings=[],
        ),
    )
    with pytest.raises(InvokeBadRequestError, match="blocked"):
        list(
            _llm()._handle_generate_stream_response(
                "gemini-2.5-flash", CREDS, iter([blocked]), [UserPromptMessage(content="hi")], "", Mock()
            )
        )


def test_stream_empty_raises():
    with pytest.raises(InvokeBadRequestError, match="empty response"):
        list(
            _llm()._handle_generate_stream_response(
                "gemini-2.5-flash", CREDS, iter([]), [UserPromptMessage(content="hi")], "", Mock()
            )
        )


# ---- embeddings batching ----


class _FakeEmbeddings:
    def __init__(self, fail_short=False):
        self.calls = []
        self.fail_short = fail_short

    def embed_content(self, model, contents, config):
        batch = [contents] if isinstance(contents, str) else list(contents)
        self.calls.append(batch)
        returned = batch[:-1] if self.fail_short and len(batch) > 1 else batch
        return SimpleNamespace(
            embeddings=[SimpleNamespace(values=[0.1, 0.2]) for _ in returned],
            metadata=SimpleNamespace(billable_character_count=sum(len(t) for t in batch)),
        )


def test_embedding_batching_limits():
    fake = _FakeEmbeddings()
    client = SimpleNamespace(models=fake)
    model = VertexAiTextEmbeddingModel([])
    texts = [f"text {i}" for i in range(30)]

    embeddings, _ = model._embedding_invoke(client=client, model="gemini-embedding-001", texts=texts[:3])
    assert [len(c) for c in fake.calls] == [1, 1, 1]
    assert len(embeddings) == 3

    fake.calls.clear()
    embeddings, _ = model._embedding_invoke(client=client, model="text-embedding-005", texts=texts)
    assert [len(c) for c in fake.calls] == [25, 5]
    assert len(embeddings) == 30


def test_stream_multi_part_terminal_chunk_single_finish():
    llm = _llm()
    chunks = [
        _response(
            [types.Part(text="one"), types.Part(text="two")],
            finish_reason=types.FinishReason.STOP,
        )
    ]
    out = list(
        llm._handle_generate_stream_response(
            "gemini-2.5-flash", CREDS, iter(chunks), [UserPromptMessage(content="hi")], "", Mock()
        )
    )
    finished = [c for c in out if c.delta.finish_reason]
    assert len(finished) == 1
    assert finished[0].delta.usage is not None


def test_stream_empty_parts_finish_reason_preserved():
    llm = _llm()
    first = _response([types.Part(text="partial")], finish_reason=None)
    terminal_empty = types.GenerateContentResponse(
        candidates=[types.Candidate(content=None, finish_reason=types.FinishReason.STOP)],
        usage_metadata=types.GenerateContentResponseUsageMetadata(
            prompt_token_count=3, candidates_token_count=2
        ),
    )
    out = list(
        llm._handle_generate_stream_response(
            "gemini-2.5-flash", CREDS, iter([first, terminal_empty]),
            [UserPromptMessage(content="hi")], "", Mock(),
        )
    )
    assert out[0].delta.message.content == "partial"
    assert out[-1].delta.finish_reason == str(types.FinishReason.STOP)


def test_nonstream_thought_image_not_surfaced():
    llm = _llm()
    thought_png = base64.b64encode(b"thought").decode()
    final_png = base64.b64encode(b"final").decode()
    response = _response(
        [
            types.Part(
                inline_data=types.Blob(mime_type="image/png", data=base64.b64decode(thought_png)),
                thought=True,
            ),
            types.Part(
                inline_data=types.Blob(mime_type="image/png", data=base64.b64decode(final_png)),
            ),
        ]
    )
    result = llm._handle_generate_response("gemini-3.1-flash-image", CREDS, response, [UserPromptMessage(content="draw")])
    content = result.message.content
    assert isinstance(content, list)
    images = [c for c in content if isinstance(c, ImagePromptMessageContent)]
    assert len(images) == 1
    assert images[0].base64_data == final_png


def test_transport_error_maps_to_connection_error():
    import requests

    from dify_plugin.errors.model import InvokeConnectionError

    result = _llm()._transform_invoke_error(requests.ConnectionError("dns failed"))
    assert isinstance(result, InvokeConnectionError)


def test_url_image_mime_sniffed_from_bytes(monkeypatch):
    import io as _io

    from PIL import Image as PILImage

    buf = _io.BytesIO()
    PILImage.new("RGB", (1, 1), color="red").save(buf, format="PNG")
    png_bytes = buf.getvalue()
    monkeypatch.setattr(llm_module, "_fetch_attachment", Mock(return_value=png_bytes))
    llm = _llm()
    message = UserPromptMessage(content=[ImagePromptMessageContent(url="https://files.example/x", format="", mime_type="")])
    content = llm._format_message_to_genai_content(message)
    inline = content["parts"][0]["inline_data"]
    assert inline["mime_type"] == "image/png"
    assert inline["data"] == base64.b64encode(png_bytes).decode()


def test_embedding_short_response_raises():
    fake = _FakeEmbeddings(fail_short=True)
    client = SimpleNamespace(models=fake)
    model = VertexAiTextEmbeddingModel([])
    with pytest.raises(InvokeError, match="returned 1 embeddings for 2 texts"):
        model._embedding_invoke(client=client, model="text-embedding-005", texts=["a", "bb"])
