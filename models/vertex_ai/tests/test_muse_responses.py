"""Wave C: Meta Muse models via the Vertex Responses API."""

import json
from unittest.mock import Mock

import pytest
from dify_plugin.entities.model.message import (
    AssistantPromptMessage,
    DocumentPromptMessageContent,
    PromptMessageTool,
    SystemPromptMessage,
    TextPromptMessageContent,
    ToolPromptMessage,
    UserPromptMessage,
)
from dify_plugin.errors.model import InvokeBadRequestError, InvokeRateLimitError

import models.llm.llm as llm_module
from models.llm._muse_responses import (
    RESPONSES_OUTPUT_KEY,
    build_request_payload,
    parse_sse_events,
)
from models.llm.llm import VertexAiLargeLanguageModel, _model_route

CREDS = {"vertex_project_id": "test-project", "vertex_location": "us-central1"}
MODEL = "muse-spark-1.3"


def _llm():
    llm = VertexAiLargeLanguageModel([])
    llm._get_access_token = lambda credentials: "fake-token"
    return llm


class FakeHTTPResponse:
    def __init__(self, status_code=200, json_data=None, lines=None, body=b""):
        self.status_code = status_code
        self._json = json_data
        self._lines = lines or []
        self._body = body
        self.closed = False

    def json(self):
        return self._json

    def iter_lines(self, decode_unicode=True):
        return iter(self._lines)

    def iter_content(self, chunk_size=65536, decode_content=True):
        return iter([self._body]) if self._body else iter(())

    def close(self):
        self.closed = True


def _sse(lines: list[str]) -> list[str]:
    return lines


COMPLETED_OUTPUT = [
    {"type": "reasoning", "id": "rs_1", "summary": [{"type": "summary_text", "text": "thinking..."}], "encrypted_content": "enc123"},
    {"type": "message", "id": "msg_1", "content": [{"type": "output_text", "text": "Hello"}]},
    {"type": "function_call", "call_id": "call_1", "name": "get_weather", "arguments": '{"city":"Porto"}'},
]


# ---- routing / validation ----


def test_muse_route_is_responses():
    assert _model_route("muse-spark-1.3") == "responses"
    assert _model_route("muse-ember-1.1") == "responses"
    assert _model_route("gemini-4-carbon") == "gemini"


def test_validate_credentials_muse_dispatches_to_responses(monkeypatch):
    calls = {}

    def fake_generate(model, credentials, messages, params, tools=None, stop=None, stream=True, user=None):
        calls.update(model=model, params=params, stream=stream, messages=messages)
        return "ok"

    llm = _llm()
    monkeypatch.setattr(llm, "_generate_muse_responses", fake_generate)
    llm.validate_credentials(MODEL, CREDS)
    assert calls["model"] == MODEL
    assert calls["stream"] is False
    assert calls["params"]["reasoning_effort"] == "minimal"
    assert isinstance(calls["messages"][0], UserPromptMessage)


# ---- payload building ----


def _resolver(content):
    return "data:image/png;base64,AAAA"


def test_payload_tools_and_params():
    tools = [
        PromptMessageTool(
            name="get_weather",
            description="Get weather",
            parameters={"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]},
        )
    ]
    payload = build_request_payload(
        model=MODEL,
        prompt_messages=[SystemPromptMessage(content="Be nice"), UserPromptMessage(content="Hi")],
        model_parameters={"reasoning_effort": "High", "max_output_tokens": 1024, "temperature": 0.5},
        tools=tools,
        stream=True,
        image_url_resolver=_resolver,
    )
    assert payload["model"] == MODEL
    assert payload["store"] is False
    assert payload["stream"] is True
    assert payload["reasoning"] == {"effort": "high"}
    assert payload["max_output_tokens"] == 1024
    assert payload["tool_choice"] == "auto"
    assert payload["tools"][0]["strict"] is False
    assert "temperature" not in payload
    assert payload["input"][0]["role"] == "system"
    assert payload["input"][1] == {"role": "user", "content": "Hi"}


def test_payload_document_rejected():
    messages = [
        UserPromptMessage(
            content=[
                DocumentPromptMessageContent(
                    base64_data="AAAA", mime_type="application/pdf", filename="a.pdf", format="pdf"
                )
            ]
        )
    ]
    with pytest.raises(InvokeBadRequestError, match="does not support"):
        build_request_payload(
            model=MODEL, prompt_messages=messages, model_parameters={}, tools=None,
            stream=False, image_url_resolver=_resolver,
        )


def test_payload_json_schema_format():
    payload = build_request_payload(
        model=MODEL,
        prompt_messages=[UserPromptMessage(content="Hi")],
        model_parameters={"json_schema": json.dumps({"type": "object", "properties": {"x": {"type": "integer"}}})},
        tools=None,
        stream=False,
        image_url_resolver=_resolver,
    )
    fmt = payload["text"]["format"]
    assert fmt["type"] == "json_schema"
    assert fmt["schema"]["properties"]["x"]["type"] == "integer"


def test_payload_opaque_replay_and_think_strip():
    stored = [
        {"type": "reasoning", "id": "rs_1", "encrypted_content": "enc123", "summary": []},
        {"type": "message", "content": [{"type": "output_text", "text": "Earlier answer"}]},
    ]
    messages = [
        AssistantPromptMessage(content="<think>\n\nsecret\n\n</think>Earlier answer", opaque_body={RESPONSES_OUTPUT_KEY: stored}),
        AssistantPromptMessage(content="<think>\n\nsecret2\n\n</think>Second answer"),
        ToolPromptMessage(content=[TextPromptMessageContent(data="sunny")], tool_call_id="call_1", name="get_weather"),
    ]
    payload = build_request_payload(
        model=MODEL, prompt_messages=messages, model_parameters={}, tools=None,
        stream=False, image_url_resolver=_resolver,
    )
    items = payload["input"]
    assert items[0] == stored[0]
    assert items[1] == stored[1]
    # Without opaque_body: text reconstructed with think block stripped.
    assert items[2]["content"][0]["text"] == "Second answer"
    assert items[3] == {"type": "function_call_output", "call_id": "call_1", "output": "sunny"}


# ---- SSE parser ----


def test_sse_multiline_data_joined():
    lines = [
        "event: response.output_text.delta",
        'data: {"type": "response.output_text.delta",',
        'data: "delta": "Hello"}',
        "",
        "data: [DONE]",
        "",
    ]
    events = list(parse_sse_events(lines))
    assert events == [{"type": "response.output_text.delta", "delta": "Hello"}]


# ---- non-stream handling ----


def _patch_post(monkeypatch, response):
    post = Mock(return_value=response)
    monkeypatch.setattr(llm_module.requests, "post", post)
    return post


def test_nonstream_response_parsed(monkeypatch):
    fake = FakeHTTPResponse(
        json_data={
            "id": "resp_1",
            "model": MODEL,
            "status": "completed",
            "output": COMPLETED_OUTPUT,
            "usage": {"input_tokens": 42, "output_tokens": 7},
        }
    )
    post = _patch_post(monkeypatch, fake)
    result = _llm()._generate_muse_responses(
        MODEL, CREDS, [UserPromptMessage(content="weather?")], {"reasoning_effort": "high"}, stream=False
    )
    assert result.message.content == "<think>\n\nthinking...\n\n</think>Hello"
    assert result.message.tool_calls[0].function.name == "get_weather"
    assert result.message.tool_calls[0].function.arguments == '{"city":"Porto"}'
    assert result.message.opaque_body[RESPONSES_OUTPUT_KEY] == COMPLETED_OUTPUT
    assert result.usage.prompt_tokens == 42
    assert result.usage.completion_tokens == 7
    # Global endpoint regardless of credential location.
    url = post.call_args.args[0]
    assert "/locations/global/publishers/meta/v1/responses" in url
    assert post.call_args.kwargs["headers"]["Authorization"] == "Bearer fake-token"
    assert post.call_args.kwargs["json"]["store"] is False


# ---- stream handling ----


def _stream_lines(terminal_type="response.completed", output=None, include_tools=True):
    events = [
        {"type": "response.reasoning_summary_text.delta", "delta": "thinking...", "output_index": 0},
        {"type": "response.output_text.delta", "delta": "Hello", "output_index": 1},
    ]
    if include_tools:
        events += [
            {"type": "response.output_item.added", "output_index": 2, "item": {"type": "function_call", "call_id": "call_1", "name": "get_weather", "arguments": ""}},
            {"type": "response.function_call_arguments.delta", "output_index": 2, "delta": '{"city":'},
            {"type": "response.function_call_arguments.delta", "output_index": 2, "delta": '"Porto"}'},
            {"type": "response.output_item.done", "output_index": 2, "item": {"type": "function_call", "call_id": "call_1", "name": "get_weather", "arguments": '{"city":"Porto"}'}},
        ]
    events.append(
        {
            "type": terminal_type,
            "response": {
                "status": "completed" if terminal_type == "response.completed" else "incomplete",
                "model": MODEL,
                "output": COMPLETED_OUTPUT if output is None else output,
                "usage": {"input_tokens": 10, "output_tokens": 5},
            },
        }
    )
    lines = []
    for event in events:
        lines.append(f"data: {json.dumps(event)}")
        lines.append("")
    return lines


def test_stream_response(monkeypatch):
    _patch_post(monkeypatch, FakeHTTPResponse(lines=_stream_lines()))
    chunks = list(
        _llm()._generate_muse_responses(MODEL, CREDS, [UserPromptMessage(content="weather?")], {}, stream=True)
    )
    text = "".join(c.delta.message.content for c in chunks if isinstance(c.delta.message.content, str))
    assert text == "<think>\n\nthinking...\n\n</think>Hello"
    terminal = chunks[-1]
    assert terminal.delta.finish_reason == "tool_calls"
    assert terminal.delta.usage.prompt_tokens == 10
    assert terminal.delta.usage.completion_tokens == 5
    assert terminal.delta.message.tool_calls[0].function.arguments == '{"city":"Porto"}'
    assert terminal.delta.message.opaque_body[RESPONSES_OUTPUT_KEY] == COMPLETED_OUTPUT


def test_stream_incomplete_maps_to_length(monkeypatch):
    # Terminal snapshot without function calls: incomplete wins over stop.
    message_only = [item for item in COMPLETED_OUTPUT if item["type"] != "function_call"]
    lines = _stream_lines("response.incomplete", output=message_only, include_tools=False)
    _patch_post(monkeypatch, FakeHTTPResponse(lines=lines))
    chunks = list(_llm()._generate_muse_responses(MODEL, CREDS, [UserPromptMessage(content="hi")], {}, stream=True))
    assert chunks[-1].delta.finish_reason == "length"


def test_http_error_mapped_before_stream(monkeypatch):
    _patch_post(monkeypatch, FakeHTTPResponse(status_code=429, body=b'{"error": "slow down"}'))
    with pytest.raises(InvokeRateLimitError):
        _llm()._generate_muse_responses(MODEL, CREDS, [UserPromptMessage(content="hi")], {}, stream=True)


def test_nonstream_failed_status_raises(monkeypatch):
    from dify_plugin.errors.model import InvokeServerUnavailableError

    _patch_post(
        monkeypatch,
        FakeHTTPResponse(
            json_data={
                "status": "failed",
                "model": MODEL,
                "error": {"code": "server_error", "message": " exploded "},
                "output": [],
            }
        ),
    )
    with pytest.raises(InvokeServerUnavailableError):
        _llm()._generate_muse_responses(MODEL, CREDS, [UserPromptMessage(content="hi")], {}, stream=False)


def test_nonstream_incomplete_filters_partial_calls(monkeypatch):
    output = [
        {"type": "message", "content": [{"type": "output_text", "text": "partial answer"}]},
        {"type": "function_call", "call_id": "call_9", "name": "get_weather", "arguments": '{"ci', "status": "incomplete"},
    ]
    _patch_post(
        monkeypatch,
        FakeHTTPResponse(
            json_data={"status": "incomplete", "model": MODEL, "output": output, "usage": {"input_tokens": 3, "output_tokens": 4}}
        ),
    )
    result = _llm()._generate_muse_responses(MODEL, CREDS, [UserPromptMessage(content="hi")], {}, stream=False)
    assert result.message.content == "partial answer"
    assert result.message.tool_calls == []
    stored = result.message.opaque_body[RESPONSES_OUTPUT_KEY]
    assert all(item.get("type") != "function_call" for item in stored)


def test_nonstream_refusal_text_surfaced(monkeypatch):
    output = [
        {"type": "message", "content": [{"type": "refusal", "refusal": "I cannot help with that."}]}
    ]
    _patch_post(
        monkeypatch,
        FakeHTTPResponse(json_data={"status": "completed", "model": MODEL, "output": output, "usage": {"input_tokens": 1, "output_tokens": 2}}),
    )
    result = _llm()._generate_muse_responses(MODEL, CREDS, [UserPromptMessage(content="hi")], {}, stream=False)
    assert result.message.content == "I cannot help with that."


def test_stream_incomplete_partial_call_not_emitted(monkeypatch):
    output = [
        {"type": "message", "content": [{"type": "output_text", "text": "working"}]},
        {"type": "function_call", "call_id": "call_9", "name": "get_weather", "arguments": '{"ci', "status": "incomplete"},
    ]
    lines = _stream_lines("response.incomplete", output=output, include_tools=False)
    _patch_post(monkeypatch, FakeHTTPResponse(lines=lines))
    chunks = list(_llm()._generate_muse_responses(MODEL, CREDS, [UserPromptMessage(content="hi")], {}, stream=True))
    terminal = chunks[-1]
    assert terminal.delta.finish_reason == "length"
    assert terminal.delta.message.tool_calls == []


def test_stream_refusal_delta_surfaced(monkeypatch):
    lines = [
        'data: {"type": "response.refusal.delta", "delta": "I cannot", "output_index": 0}',
        "",
        'data: {"type": "response.refusal.delta", "delta": " help with that.", "output_index": 0}',
        "",
        'data: {"type": "response.completed", "response": {"status": "completed", "model": "muse-spark-1.3", "output": [], "usage": {"input_tokens": 1, "output_tokens": 2}}}',
        "",
    ]
    _patch_post(monkeypatch, FakeHTTPResponse(lines=lines))
    chunks = list(_llm()._generate_muse_responses(MODEL, CREDS, [UserPromptMessage(content="hi")], {}, stream=True))
    text = "".join(c.delta.message.content for c in chunks if isinstance(c.delta.message.content, str))
    assert text == "I cannot help with that."
    assert chunks[-1].delta.finish_reason == "stop"


def test_arguments_dict_serialized_as_json():
    from models.llm.llm import VertexAiLargeLanguageModel as _LLM

    calls = _LLM._muse_tool_calls_from_output(
        [{"type": "function_call", "call_id": "c1", "name": "f", "arguments": {"city": "Porto"}}]
    )
    assert calls[0].function.arguments == '{"city": "Porto"}'


def test_sse_bytes_lines_decoded_utf8():
    lines = [
        'data: {"type": "response.output_text.delta", "delta": "café ☕"}'.encode("utf-8"),
        b"",
    ]
    events = list(parse_sse_events(lines))
    assert events[0]["delta"] == "café ☕"


def test_access_token_refresh_failure_is_authorization_error(monkeypatch):
    import base64 as _b64
    import json as _json

    import google.auth.exceptions

    from dify_plugin.errors.model import InvokeAuthorizationError

    class _BadCreds:
        valid = False

        def refresh(self, request):
            raise google.auth.exceptions.RefreshError(
                "invalid_grant: Invalid grant: account not found"
            )

    fake_info = {
        "type": "service_account",
        "project_id": "p",
        "private_key_id": "kid",
        "private_key": "-----BEGIN RSA PRIVATE KEY-----\nMIIBOgIBAAJBAK\n-----END RSA PRIVATE KEY-----\n",
        "client_email": "sa@p.iam.gserviceaccount.com",
        "token_uri": "https://oauth2.googleapis.com/token",
    }
    key_b64 = _b64.b64encode(_json.dumps(fake_info).encode()).decode()
    monkeypatch.setattr(
        llm_module.service_account.Credentials,
        "from_service_account_info",
        classmethod(lambda cls, info, scopes=None: _BadCreds()),
    )
    with pytest.raises(InvokeAuthorizationError, match="Failed to refresh Google credentials"):
        VertexAiLargeLanguageModel([])._get_access_token({"vertex_service_account_key": key_b64})


def test_failed_event_mapped(monkeypatch):
    lines = [
        'data: {"type": "response.failed", "response": {"status": "failed", "error": {"code": "rate_limit_exceeded", "message": "too many"}}}',
        "",
    ]
    _patch_post(monkeypatch, FakeHTTPResponse(lines=lines))
    with pytest.raises(InvokeRateLimitError):
        list(_llm()._generate_muse_responses(MODEL, CREDS, [UserPromptMessage(content="hi")], {}, stream=True))
