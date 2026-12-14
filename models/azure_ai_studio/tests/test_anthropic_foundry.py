import io
import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from urllib import error as urllib_error

import pytest
from dify_plugin.entities.model.llm import LLMResult, LLMResultChunk
from dify_plugin.entities.model.message import (
    AssistantPromptMessage,
    ImagePromptMessageContent,
    PromptMessage,
    PromptMessageTool,
    SystemPromptMessage,
    TextPromptMessageContent,
    ToolPromptMessage,
    UserPromptMessage,
)
from dify_plugin.errors.model import (
    CredentialsValidateFailedError,
    InvokeAuthorizationError,
    InvokeBadRequestError,
    InvokeConnectionError,
    InvokeRateLimitError,
    InvokeServerUnavailableError,
)

from models.llm.llm import AzureAIStudioLargeLanguageModel


class _FakeHTTPResponse:
    def __init__(self, body_bytes: bytes = b"{}", lines: list[bytes] | None = None):
        self._body_bytes = body_bytes
        self._lines = lines if lines is not None else body_bytes.splitlines(keepends=True)
        self.closed = False

    def read(self) -> bytes:
        return self._body_bytes

    def __iter__(self):
        return iter(self._lines)

    def close(self) -> None:
        self.closed = True


def _make_model() -> AzureAIStudioLargeLanguageModel:
    return AzureAIStudioLargeLanguageModel([])


# ---------------------------------------------------------------------------
# 1. Endpoint detection & URL normalization
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("endpoint", "expected_url"),
    [
        (
            "https://my-res.services.ai.azure.com/anthropic",
            "https://my-res.services.ai.azure.com/anthropic/v1/messages",
        ),
        (
            "https://my-res.services.ai.azure.com/anthropic/",
            "https://my-res.services.ai.azure.com/anthropic/v1/messages",
        ),
        (
            "https://my-res.services.ai.azure.com/anthropic/v1",
            "https://my-res.services.ai.azure.com/anthropic/v1/messages",
        ),
        (
            "https://my-res.services.ai.azure.com/anthropic/v1/messages",
            "https://my-res.services.ai.azure.com/anthropic/v1/messages",
        ),
        (
            "https://my-res.services.ai.azure.com/anthropic/messages",
            "https://my-res.services.ai.azure.com/anthropic/v1/messages",
        ),
        (
            "https://my-res.services.ai.azure.com/anthropic/v1/messages?api-version=2024-05-01-preview",
            "https://my-res.services.ai.azure.com/anthropic/v1/messages",
        ),
        (
            "https://my-res.services.ai.azure.com/Anthropic/V1/Messages",
            "https://my-res.services.ai.azure.com/Anthropic/v1/messages",
        ),
        (
            "https://apim.example.com/team/anthropic",
            "https://apim.example.com/team/anthropic/v1/messages",
        ),
    ],
)
def test_anthropic_endpoint_detection_and_normalization_positive(endpoint: str, expected_url: str):
    model = _make_model()
    assert model._is_anthropic_foundry_endpoint(endpoint) is True
    assert model._anthropic_messages_url(endpoint) == expected_url


@pytest.mark.parametrize(
    "endpoint",
    [
        "https://my-res.services.ai.azure.com/models",
        "https://my-res.openai.azure.com/openai/deployments/claude",
        "https://my-res.services.ai.azure.com/anthropic-proxy/models",
        "",
        None,
    ],
)
def test_anthropic_endpoint_detection_negative(endpoint):
    model = _make_model()
    assert model._is_anthropic_foundry_endpoint(endpoint) is False


# ---------------------------------------------------------------------------
# 2. Prompt message conversion
# ---------------------------------------------------------------------------


def test_convert_prompt_messages_system_user_assistant_and_parallel_tools():
    model = _make_model()
    messages = [
        SystemPromptMessage(content="First system instruction."),
        SystemPromptMessage(
            content=[
                TextPromptMessageContent(data="Second instruction."),
                TextPromptMessageContent(data="Third instruction."),
            ]
        ),
        UserPromptMessage(
            content=[
                TextPromptMessageContent(data="Describe these images:"),
                ImagePromptMessageContent(format="png", mime_type="image/png", base64_data="AQID"),
                ImagePromptMessageContent(
                    format="jpeg", mime_type="image/jpeg", url="https://example.com/cat.jpg"
                ),
            ]
        ),
        AssistantPromptMessage(
            content="Let me run two tools.",
            tool_calls=[
                AssistantPromptMessage.ToolCall(
                    id="call_dict",
                    type="function",
                    function=AssistantPromptMessage.ToolCall.ToolCallFunction(
                        name="get_weather", arguments='{"city": "Tokyo"}'
                    ),
                ),
                AssistantPromptMessage.ToolCall(
                    id="call_list",
                    type="function",
                    function=AssistantPromptMessage.ToolCall.ToolCallFunction(
                        name="list_tool", arguments="[1, 2]"
                    ),
                ),
                AssistantPromptMessage.ToolCall(
                    id="call_bad_json",
                    type="function",
                    function=AssistantPromptMessage.ToolCall.ToolCallFunction(
                        name="bad_json_tool", arguments="{not-json"
                    ),
                ),
            ],
        ),
        ToolPromptMessage(content="Sunny, 20C", name="get_weather", tool_call_id="call_dict"),
        ToolPromptMessage(content="ok", name="list_tool", tool_call_id="call_list"),
    ]

    system, converted = model._convert_prompt_messages_to_anthropic(messages)

    assert system == "First system instruction.\n\nSecond instruction.\n\nThird instruction."
    assert len(converted) == 3

    assert converted[0] == {
        "role": "user",
        "content": [
            {"type": "text", "text": "Describe these images:"},
            {
                "type": "image",
                "source": {"type": "base64", "media_type": "image/png", "data": "AQID"},
            },
            {"type": "image", "source": {"type": "url", "url": "https://example.com/cat.jpg"}},
        ],
    }

    assert converted[1] == {
        "role": "assistant",
        "content": [
            {"type": "text", "text": "Let me run two tools."},
            {
                "type": "tool_use",
                "id": "call_dict",
                "name": "get_weather",
                "input": {"city": "Tokyo"},
            },
            {"type": "tool_use", "id": "call_list", "name": "list_tool", "input": {"raw": [1, 2]}},
            {
                "type": "tool_use",
                "id": "call_bad_json",
                "name": "bad_json_tool",
                "input": {"raw": "{not-json"},
            },
        ],
    }

    # Parallel ToolPromptMessages must merge into one alternating user turn
    assert converted[2] == {
        "role": "user",
        "content": [
            {"type": "tool_result", "tool_use_id": "call_dict", "content": "Sunny, 20C"},
            {"type": "tool_result", "tool_use_id": "call_list", "content": "ok"},
        ],
    }


def test_convert_prompt_messages_unknown_type_raises():
    class CustomMessage(PromptMessage):
        role: str = "custom"

    model = _make_model()
    custom_msg = CustomMessage(content="x")
    with pytest.raises(ValueError, match="Unknown message type"):
        model._convert_prompt_messages_to_anthropic([custom_msg])


# ---------------------------------------------------------------------------
# 3. Payload preparation
# ---------------------------------------------------------------------------


def test_prepare_anthropic_payload_parameters_and_max_tokens_precedence():
    model = _make_model()
    tools = [
        PromptMessageTool(
            name="search",
            description="Search docs",
            parameters={"type": "object", "properties": {"q": {"type": "string"}}},
        )
    ]

    # Absent or explicitly None sampling params omitted; OpenAI-only params excluded
    payload = model._prepare_anthropic_payload(
        model="claude-opus-5-5",
        prompt_messages=[UserPromptMessage(content="hi")],
        model_parameters={
            "temperature": None,
            "top_p": 0.99,
            "top_k": 40,
            "max_completion_tokens": 1024,
            "seed": 42,
            "presence_penalty": 0.5,
            "frequency_penalty": 0.2,
            "reasoning_effort": "high",
            "response_format": "json_object",
            "stop": ["USER_STOP"],
        },
        tools=tools,
        stop=["SYS_STOP"],
        stream=False,
    )

    assert payload["model"] == "claude-opus-5-5"
    assert payload["max_tokens"] == 1024
    assert payload["top_p"] == 0.99
    assert payload["top_k"] == 40
    assert payload["stop_sequences"] == ["USER_STOP", "SYS_STOP"]
    assert payload["stream"] is False
    assert payload["tools"] == [
        {
            "name": "search",
            "description": "Search docs",
            "input_schema": {"type": "object", "properties": {"q": {"type": "string"}}},
        }
    ]
    for excluded in (
        "temperature",
        "max_completion_tokens",
        "seed",
        "presence_penalty",
        "frequency_penalty",
        "reasoning_effort",
        "response_format",
    ):
        assert excluded not in payload

    # max_tokens takes priority over max_completion_tokens, and defaults to 4096 when omitted
    p_explicit = model._prepare_anthropic_payload(
        model="claude-opus-5-5",
        prompt_messages=[UserPromptMessage(content="hi")],
        model_parameters={"max_tokens": 256, "max_completion_tokens": 1024},
        stream=True,
    )
    assert p_explicit["max_tokens"] == 256

    p_default = model._prepare_anthropic_payload(
        model="claude-opus-5-5",
        prompt_messages=[UserPromptMessage(content="hi")],
        model_parameters={},
        stream=True,
    )
    assert p_default["max_tokens"] == 4096


# ---------------------------------------------------------------------------
# 4. Non-streaming _invoke
# ---------------------------------------------------------------------------


def test_invoke_anthropic_non_stream_text_and_tool_use():
    model = _make_model()
    captured_requests = []
    fake_body = json.dumps(
        {
            "id": "msg_123",
            "type": "message",
            "role": "assistant",
            "content": [
                {"type": "text", "text": "Checking weather..."},
                {
                    "type": "tool_use",
                    "id": "toolu_01",
                    "name": "get_weather",
                    "input": {"city": "Paris"},
                },
            ],
            "usage": {"input_tokens": 15, "output_tokens": 25},
        }
    ).encode("utf-8")
    fake_resp = _FakeHTTPResponse(body_bytes=fake_body)

    def fake_urlopen(req, timeout=None):
        captured_requests.append((req, timeout))
        return fake_resp

    with (
        patch("models.llm.llm.urllib_request.urlopen", side_effect=fake_urlopen),
        patch("models.llm.llm.ChatCompletionsClient") as mock_azure_client,
    ):
        result = model._invoke(
            model="claude-opus-5-5",
            credentials={
                "endpoint": "https://my-res.services.ai.azure.com/anthropic",
                "api_key": "foundry-secret-key",
            },
            prompt_messages=[UserPromptMessage(content="Weather in Paris?")],
            model_parameters={"temperature": 0.2},
            stream=False,
        )

    mock_azure_client.assert_not_called()
    assert isinstance(result, LLMResult)
    assert result.message.content == "Checking weather..."
    assert len(result.message.tool_calls) == 1
    tc = result.message.tool_calls[0]
    assert tc.id == "toolu_01"
    assert tc.function.name == "get_weather"
    assert json.loads(tc.function.arguments) == {"city": "Paris"}
    assert result.usage.prompt_tokens == 15
    assert result.usage.completion_tokens == 25
    assert result.usage.total_tokens == 40
    assert fake_resp.closed is True

    req, timeout = captured_requests[0]
    assert req.full_url == "https://my-res.services.ai.azure.com/anthropic/v1/messages"
    headers = {k.lower(): v for k, v in req.header_items()}
    assert headers["x-api-key"] == "foundry-secret-key"
    assert headers["anthropic-version"] == "2023-06-01"
    assert headers["content-type"] == "application/json"
    assert timeout == 300


# ---------------------------------------------------------------------------
# 5. Streaming _invoke
# ---------------------------------------------------------------------------


def _sse_lines(events: list[tuple[str, dict]]) -> list[bytes]:
    lines: list[bytes] = []
    for event_name, data in events:
        lines.append(f"event: {event_name}\r\n".encode())
        lines.append(f"data: {json.dumps(data)}\r\n".encode())
        lines.append(b"\r\n")
    return lines


def test_invoke_anthropic_stream_text_tools_usage_and_close():
    model = _make_model()
    sse_payload = _sse_lines(
        [
            (
                "message_start",
                {
                    "type": "message_start",
                    "message": {"id": "msg_1", "usage": {"input_tokens": 12, "output_tokens": 1}},
                },
            ),
            (
                "content_block_start",
                {
                    "type": "content_block_start",
                    "index": 0,
                    "content_block": {"type": "text", "text": ""},
                },
            ),
            (
                "content_block_delta",
                {
                    "type": "content_block_delta",
                    "index": 0,
                    "delta": {"type": "text_delta", "text": "Hello "},
                },
            ),
            (
                "content_block_delta",
                {
                    "type": "content_block_delta",
                    "index": 0,
                    "delta": {"type": "text_delta", "text": "world"},
                },
            ),
            ("content_block_stop", {"type": "content_block_stop", "index": 0}),
            (
                "content_block_start",
                {
                    "type": "content_block_start",
                    "index": 1,
                    "content_block": {
                        "type": "tool_use",
                        "id": "call_1",
                        "name": "lookup",
                        "input": {},
                    },
                },
            ),
            (
                "content_block_delta",
                {
                    "type": "content_block_delta",
                    "index": 1,
                    "delta": {"type": "input_json_delta", "partial_json": '{"id": '},
                },
            ),
            (
                "content_block_delta",
                {
                    "type": "content_block_delta",
                    "index": 1,
                    "delta": {"type": "input_json_delta", "partial_json": '"42"}'},
                },
            ),
            ("content_block_stop", {"type": "content_block_stop", "index": 1}),
            (
                "content_block_start",
                {
                    "type": "content_block_start",
                    "index": 2,
                    "content_block": {
                        "type": "tool_use",
                        "id": "call_2",
                        "name": "ping",
                        "input": {},
                    },
                },
            ),
            ("content_block_stop", {"type": "content_block_stop", "index": 2}),
            (
                "message_delta",
                {
                    "type": "message_delta",
                    "delta": {"stop_reason": "tool_use"},
                    "usage": {"output_tokens": 30},
                },
            ),
            ("message_stop", {"type": "message_stop"}),
        ]
    )
    fake_resp = _FakeHTTPResponse(lines=sse_payload)

    with patch("models.llm.llm.urllib_request.urlopen", return_value=fake_resp):
        chunks = list(
            model._invoke(
                model="claude-opus-5-5",
                credentials={
                    "endpoint": "https://my-res.services.ai.azure.com/anthropic/v1",
                    "api_key": "k",
                },
                prompt_messages=[UserPromptMessage(content="hi")],
                model_parameters={},
                stream=True,
            )
        )

    assert fake_resp.closed is True
    assert all(isinstance(c, LLMResultChunk) for c in chunks)
    texts = [c.delta.message.content for c in chunks if c.delta.message.content]
    assert texts == ["Hello ", "world"]

    tool_chunks = [c for c in chunks if c.delta.message.tool_calls]
    assert len(tool_chunks) == 2
    assert tool_chunks[0].delta.message.tool_calls[0].id == "call_1"
    assert tool_chunks[0].delta.message.tool_calls[0].function.arguments == '{"id": "42"}'
    assert tool_chunks[1].delta.message.tool_calls[0].id == "call_2"
    assert tool_chunks[1].delta.message.tool_calls[0].function.arguments == "{}"

    final_chunk = chunks[-1]
    assert final_chunk.delta.finish_reason == "tool_use"
    assert final_chunk.delta.usage is not None
    assert final_chunk.delta.usage.prompt_tokens == 12
    assert final_chunk.delta.usage.completion_tokens == 30
    assert final_chunk.delta.usage.total_tokens == 42


def test_invoke_anthropic_stream_early_close_closes_response():
    model = _make_model()
    sse_payload = _sse_lines(
        [
            (
                "content_block_delta",
                {
                    "type": "content_block_delta",
                    "index": 0,
                    "delta": {"type": "text_delta", "text": "part1"},
                },
            ),
            (
                "content_block_delta",
                {
                    "type": "content_block_delta",
                    "index": 0,
                    "delta": {"type": "text_delta", "text": "part2"},
                },
            ),
        ]
    )
    fake_resp = _FakeHTTPResponse(lines=sse_payload)

    with patch("models.llm.llm.urllib_request.urlopen", return_value=fake_resp):
        gen = model._invoke(
            model="claude-opus-5-5",
            credentials={
                "endpoint": "https://my-res.services.ai.azure.com/anthropic",
                "api_key": "k",
            },
            prompt_messages=[UserPromptMessage(content="hi")],
            model_parameters={},
            stream=True,
        )
        first = next(gen)
        assert first.delta.message.content == "part1"
        gen.close()

    assert fake_resp.closed is True


@pytest.mark.parametrize(
    ("err_type", "expected_exc"),
    [
        ("rate_limit_error", InvokeRateLimitError),
        ("overloaded_error", InvokeServerUnavailableError),
        ("authentication_error", InvokeAuthorizationError),
        ("invalid_request_error", InvokeBadRequestError),
    ],
)
def test_invoke_anthropic_stream_sse_error_mapping(err_type: str, expected_exc: type[Exception]):
    model = _make_model()
    sse_payload = _sse_lines(
        [("error", {"type": "error", "error": {"type": err_type, "message": f"boom {err_type}"}})]
    )
    fake_resp = _FakeHTTPResponse(lines=sse_payload)

    with patch("models.llm.llm.urllib_request.urlopen", return_value=fake_resp):
        gen = model._invoke(
            model="claude-opus-5-5",
            credentials={
                "endpoint": "https://my-res.services.ai.azure.com/anthropic",
                "api_key": "k",
            },
            prompt_messages=[UserPromptMessage(content="hi")],
            model_parameters={},
            stream=True,
        )
        with pytest.raises(expected_exc, match=err_type):
            list(gen)

    assert fake_resp.closed is True


# ---------------------------------------------------------------------------
# 6. HTTP & network error mapping
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("code", "expected_exc"),
    [
        (401, InvokeAuthorizationError),
        (403, InvokeAuthorizationError),
        (429, InvokeRateLimitError),
        (500, InvokeServerUnavailableError),
        (503, InvokeServerUnavailableError),
        (400, InvokeBadRequestError),
        (404, InvokeBadRequestError),
    ],
)
def test_invoke_anthropic_http_error_mapping(code: int, expected_exc: type[Exception]):
    model = _make_model()
    http_err = urllib_error.HTTPError(
        url="https://my-res.services.ai.azure.com/anthropic/v1/messages",
        code=code,
        msg="err",
        hdrs=None,
        fp=io.BytesIO(f"http {code} body".encode()),
    )

    with (
        patch("models.llm.llm.urllib_request.urlopen", side_effect=http_err),
        pytest.raises(expected_exc, match=f"http {code} body"),
    ):
        model._invoke(
            model="claude-opus-5-5",
            credentials={
                "endpoint": "https://my-res.services.ai.azure.com/anthropic",
                "api_key": "k",
            },
            prompt_messages=[UserPromptMessage(content="hi")],
            model_parameters={},
            stream=False,
        )


@pytest.mark.parametrize("exc", [urllib_error.URLError("dns fail"), TimeoutError("timed out")])
def test_invoke_anthropic_connection_error_mapping(exc: Exception):
    model = _make_model()
    with (
        patch("models.llm.llm.urllib_request.urlopen", side_effect=exc),
        pytest.raises(InvokeConnectionError),
    ):
        model._invoke(
            model="claude-opus-5-5",
            credentials={
                "endpoint": "https://my-res.services.ai.azure.com/anthropic",
                "api_key": "k",
            },
            prompt_messages=[UserPromptMessage(content="hi")],
            model_parameters={},
            stream=False,
        )


# ---------------------------------------------------------------------------
# 7. validate_credentials
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "credentials",
    [
        {"endpoint": "", "api_key": "k"},
        {"endpoint": "https://my-res.services.ai.azure.com/anthropic", "api_key": ""},
    ],
)
def test_validate_credentials_requires_endpoint_and_api_key(credentials: dict):
    model = _make_model()
    with (
        patch("models.llm.llm.urllib_request.urlopen") as mock_open,
        pytest.raises(CredentialsValidateFailedError, match="endpoint and api_key"),
    ):
        model.validate_credentials(model="claude-opus-5-5", credentials=credentials)
    mock_open.assert_not_called()


def test_validate_credentials_anthropic_success_and_http_error():
    model = _make_model()
    captured = []
    fake_resp = _FakeHTTPResponse(
        body_bytes=b'{"id":"msg_ping","content":[{"type":"text","text":"pong"}]}'
    )

    def fake_urlopen(req, timeout=None):
        captured.append((req, timeout))
        return fake_resp

    with (
        patch("models.llm.llm.urllib_request.urlopen", side_effect=fake_urlopen),
        patch("models.llm.llm.ChatCompletionsClient") as mock_azure_client,
    ):
        model.validate_credentials(
            model="claude-opus-5-5",
            credentials={
                "endpoint": "https://my-res.services.ai.azure.com/anthropic",
                "api_key": "valid-key",
            },
        )

    mock_azure_client.assert_not_called()
    assert fake_resp.closed is True
    req, timeout = captured[0]
    assert timeout == 30
    sent_payload = json.loads(req.data.decode("utf-8"))
    assert sent_payload["max_tokens"] == 16
    assert sent_payload["stream"] is False
    assert "temperature" not in sent_payload
    assert "top_p" not in sent_payload

    http_err = urllib_error.HTTPError(
        url="https://my-res.services.ai.azure.com/anthropic/v1/messages",
        code=401,
        msg="Unauthorized",
        hdrs=None,
        fp=io.BytesIO(b'{"error":{"message":"invalid x-api-key"}}'),
    )
    with (
        patch("models.llm.llm.urllib_request.urlopen", side_effect=http_err),
        pytest.raises(CredentialsValidateFailedError, match="invalid x-api-key"),
    ):
        model.validate_credentials(
            model="claude-opus-5-5",
            credentials={
                "endpoint": "https://my-res.services.ai.azure.com/anthropic",
                "api_key": "bad-key",
            },
        )


def test_validate_credentials_non_foundry_uses_chat_completions_client():
    model = _make_model()
    fake_client = MagicMock()
    with patch("models.llm.llm.ChatCompletionsClient", return_value=fake_client) as mock_cls:
        model.validate_credentials(
            model="gpt-4o",
            credentials={
                "endpoint": "https://my-res.services.ai.azure.com/models",
                "api_key": "azure-key",
                "api_version": "2024-05-01-preview",
            },
        )
    mock_cls.assert_called_once()
    fake_client.complete.assert_called_once()


# ---------------------------------------------------------------------------
# 8. Standard Azure AI Studio regression
# ---------------------------------------------------------------------------


def test_standard_azure_invoke_regression():
    model = _make_model()
    fake_client = MagicMock()
    fake_client.complete.return_value = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content="azure ok", tool_calls=[]))],
        usage=SimpleNamespace(prompt_tokens=5, completion_tokens=3),
        system_fingerprint="fp_1",
    )

    with patch("models.llm.llm.ChatCompletionsClient", return_value=fake_client):
        result = model._invoke(
            model="gpt-4o",
            credentials={
                "endpoint": "https://my-res.services.ai.azure.com/models",
                "api_key": "azure-key",
            },
            prompt_messages=[UserPromptMessage(content="hello")],
            model_parameters={
                "temperature": 0.5,
                "response_format": "json_object",
                "stop": ["a", "b", "c"],
            },
            stop=["d", "e"],
            stream=False,
        )

    assert result.message.content == "azure ok"
    kwargs = fake_client.complete.call_args.kwargs
    assert kwargs["temperature"] == 0.5
    assert "top_p" not in kwargs
    assert kwargs["response_format"] == {"type": "json_object"}
    assert kwargs["stop"] == ["a", "b", "c", "d"]
