import base64
import binascii
import io
import ipaddress
import json
import logging
import socket
from collections.abc import Generator, Mapping, Sequence
from decimal import Decimal
from typing import Any, Optional, Union, cast
from urllib.parse import urljoin, urlsplit

import anthropic
import charset_normalizer
import google.auth
import google.auth.transport.requests
import requests
from PIL import Image
from anthropic import AnthropicVertex, Stream
from anthropic.types import (
    ContentBlockDeltaEvent,
    ContentBlockStartEvent,
    Message,
    MessageDeltaEvent,
    MessageStartEvent,
    MessageStopEvent,
    MessageStreamEvent,
)
from mistralai.gcp.client import MistralGCP
from dify_plugin.entities.model.llm import LLMResult, LLMResultChunk, LLMResultChunkDelta, LLMUsage
from dify_plugin.entities.model.message import (
    AssistantPromptMessage,
    DocumentPromptMessageContent,
    ImagePromptMessageContent,
    PromptMessage,
    PromptMessageContentType,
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
    InvokeError,
    InvokeRateLimitError,
    InvokeServerUnavailableError,
)
from dify_plugin.interfaces.model.large_language_model import LargeLanguageModel
from google import genai
from google.api_core import exceptions
from google.genai import errors as genai_errors
from google.genai import types
from google.oauth2 import service_account

from models.common import decode_service_account_info, map_api_status_error, map_transport_error

# gemini-helium is the Gemini 4-family successor to Hydrogen; its model ID
# carries no "4" prefix, so family membership is by explicit set inclusion.
GEMINI_4_XHIGH = {"gemini-4-neon", "gemini-4-hydrogen", "gemini-helium"}
GEMINI_4_MODELS = {"gemini-4-argon", "gemini-4-carbon"} | GEMINI_4_XHIGH

GLOBAL_ONLY_MODELS_DEFAULT = [
    "gemini-2.5-computer-use-preview-10-2025",
    "gemini-2.5-flash-lite-preview-06-17",
    "gemini-2.5-flash-lite-preview-09-2025",
    "gemini-2.5-flash-preview-09-2025",
    "gemini-2.5-pro-preview-06-05",
    "gemini-3-flash-preview",
    "gemini-3-pro-preview",
    "gemini-3.1-flash-lite-preview",
    "gemini-3.1-flash-lite",
    "gemini-3.1-pro-preview",
    "gemini-3.1-flash-image-preview",
    "gemini-3.1-flash-image",
    "gemini-3.5-flash",
    "gemini-3.5-flash-lite",
    "gemini-3.6-flash",
    "gemini-3.7-flash",
    "gemini-3.8-flash",
    "gemini-3-pro-image",
    "gemini-3.1-flash-lite-image",
    "gemini-nano-banana-2.1",
    "gemini-nano-banana-3",
]
IMAGE_GENERATION_MODELS = {
    "gemini-3.1-flash-image-preview",
    "gemini-3.1-flash-image",
    "gemini-3.1-flash-lite-image",
    "gemini-3-pro-image",
    "gemini-nano-banana-2.1",
    "gemini-nano-banana-3",
}
# Image models whose endpoints reject thinkingConfig; it is stripped for these
# (Nano Banana 2.1 accepts thinking levels, the flash-image family does not).
IMAGE_MODELS_WITHOUT_THINKING_CONFIG = {
    "gemini-3.1-flash-image-preview",
    "gemini-3.1-flash-image",
    "gemini-3.1-flash-lite-image",
    "gemini-nano-banana-3",
    # Always thinks at HIGH server-side; only include_thoughts is honored.
    "gemini-3-pro-image",
}
# Models that reject sampling parameters (temperature/top_p/top_k et al.):
# Gemini 4 ignores them server-side but thinking_budget hard-400s, and the
# Nano Banana 2.1/3 endpoints reject sampling params outright.
NO_SAMPLING_MODELS = GEMINI_4_MODELS | {
    "gemini-3.8-flash",
    "gemini-nano-banana-2.1",
    "gemini-nano-banana-3",
}
# Model families driven by thinking_level (mutually exclusive with budgets).
THINKING_LEVEL_PREFIXES = ("gemini-3", "gemini-4")
# For more information about the models, please refer to https://ai.google.dev/gemini-api/docs/thinking
DEFAULT_NO_THINKING_MODELS = ["gemini-2.5-flash-lite"]

# Bypass thought signature validation for function calls in multi-turn conversations.
# This is officially supported by Google for platforms that manage conversation history.
# See: https://ai.google.dev/gemini-api/docs/thought-signatures#faqs
DEFAULT_THOUGHT_SIGNATURE = "skip_thought_signature_validator"

# Separator used to encode thought_signature into ToolCall.id field
# Format: "{function_name}::sig::{base64_encoded_signature}"
SIGNATURE_SEPARATOR = "::sig::"

# Regions where Vertex AI Model Garden currently serves Mistral AI models.
MISTRAL_SUPPORTED_REGIONS = {"europe-west4", "us-central1"}

# Claude models that run adaptive thinking when the `thinking` field is omitted
# and accept `thinking: {type: "disabled"}`.
# Dify messages cannot carry thinking signatures, so thinking is turned off
# from the first tool-capable request (including the initial one) instead of
# replaying blocks it can't rebuild; keeping the mode stable across the
# whole tool loop avoids a mid-loop thinking-type change. Not valid for
# every model: Claude Opus 5.5, Claude Opus 5.6, Claude Sonnet 5.6 and the
# Claude Fable family run adaptive thinking always on, and Claude Sonnet
# 5.5 rejects disabled thinking.
CLAUDE_ADAPTIVE_THINKING_DEFAULT_MODELS = (
    "claude-sonnet-5",
    "claude-opus-5",
    "claude-haiku-5-5",
)

# Claude models whose online availability on Vertex AI is limited to the
# us/eu multi-region and global endpoints (us-east5 serves batch
# predictions only). Configured single-region locations are rejected
# instead of silently routed to an unsupported endpoint.
CLAUDE_US_ONLY_MODELS = (
    "claude-opus-4-7",
    "claude-opus-4-8",
    "claude-sonnet-5",
    "claude-opus-5",
    "claude-opus-5-5",
    "claude-opus-5-6",
    "claude-sonnet-5-5",
    "claude-sonnet-5-6",
    "claude-haiku-5-5",
    "claude-fable-5",
    "claude-fable-5-1",
    "claude-fable-5-2",
)

# Anthropic caps a request at 32 MB and base64 grows data by 4/3, so keep each
# document well below that to leave room for the rest of the request.
CLAUDE_MAX_DOCUMENT_BYTES = 20 * 1024 * 1024
# Documents from every turn are re-sent, so also bound their encoded total.
CLAUDE_MAX_REQUEST_ATTACHMENT_BYTES = 30 * 1024 * 1024
# Gemini inline parts are recommended to stay at or below 20 MB per part.
GEMINI_MAX_INLINE_BYTES = 20 * 1024 * 1024

# Cloud metadata endpoints outside the link-local range (Alibaba Cloud, AWS IPv6).
METADATA_NETWORKS = (ipaddress.ip_network("100.100.100.200/32"), ipaddress.ip_network("fd00:ec2::254/128"))
NAT64_NETWORK = ipaddress.ip_network("64:ff9b::/96")
MAX_ATTACHMENT_REDIRECTS = 3

# The Vertex client reports mid-stream SSE errors inside an HTTP 200 response.
CLAUDE_ERROR_TYPE_MAPPING: dict[str, type[InvokeError]] = {
    "invalid_request_error": InvokeBadRequestError,
    "request_too_large": InvokeBadRequestError,
    "not_found_error": InvokeBadRequestError,
    "permission_error": InvokeBadRequestError,
    "authentication_error": InvokeAuthorizationError,
    "rate_limit_error": InvokeRateLimitError,
    "api_error": InvokeServerUnavailableError,
    "overloaded_error": InvokeServerUnavailableError,
}
CLAUDE_STATUS_MAPPING: dict[int, type[InvokeError]] = {
    413: InvokeBadRequestError,
    500: InvokeServerUnavailableError,
    502: InvokeServerUnavailableError,
    503: InvokeServerUnavailableError,
    504: InvokeServerUnavailableError,
}

logger = logging.getLogger(__name__)


def _model_route(model: str) -> str:
    """Return the backend route for a model id ("anthropic" | "mistral" | "responses" | "gemini")."""
    if "claude" in model:
        return "anthropic"
    if "mistral" in model or "codestral" in model:
        return "mistral"
    if model.startswith("muse-"):
        # Meta Muse partner models are served via the Responses API
        # (publishers/meta/v1/responses), not generateContent.
        return "responses"
    return "gemini"


def _is_claude_model(model: str, model_ids: Sequence[str]) -> bool:
    """Match a model id exactly or as a dated `<id>@<version>` snapshot, never as a prefix of a newer model."""
    return any(model == model_id or model.startswith(f"{model_id}@") for model_id in model_ids)


def _parse_claude_tool_input(arguments: Optional[str]) -> dict:
    """Parse stored tool call arguments, falling back to an empty object when they are not a JSON object."""
    try:
        parsed = json.loads(arguments or "{}")
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _redact_url(url: str) -> str:
    """Drop the query string so signed URLs do not leak into error messages."""
    return urlsplit(url)._replace(query="", fragment="").geturl()


def _is_metadata_address(ip: Union[ipaddress.IPv4Address, ipaddress.IPv6Address]) -> bool:
    """Whether an address can reach a cloud metadata endpoint, including IPv6 forms that embed an IPv4 address."""
    if ip.version == 6:
        embedded = ip.ipv4_mapped or ip.sixtofour
        if embedded is None and ip in NAT64_NETWORK:
            embedded = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
        if embedded is not None and _is_metadata_address(embedded):
            return True
    return ip.is_link_local or any(ip in network for network in METADATA_NETWORKS)


def _check_attachment_url(url: str) -> None:
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise InvokeBadRequestError(f"Unsupported attachment url {_redact_url(url)}")
    try:
        addresses = {info[4][0] for info in socket.getaddrinfo(parts.hostname, parts.port or None)}
    except socket.gaierror as ex:
        raise InvokeBadRequestError(f"Failed to resolve attachment url {_redact_url(url)}, {ex}")
    if any(_is_metadata_address(ipaddress.ip_address(address.split("%")[0])) for address in addresses):
        raise InvokeBadRequestError(f"Attachment url {_redact_url(url)} points to a link-local or metadata address")


def _fetch_attachment(url: str, max_bytes: int) -> bytes:
    """
    Download a URL attachment, bounded to ``max_bytes`` decoded bytes.

    Only http(s) is allowed and hosts that resolve to link-local or cloud metadata
    addresses are refused, re-checked on every redirect. Private addresses stay
    reachable because Dify's own file URLs often point at an internal host. The
    check resolves the host separately from the request, so it does not stop DNS
    rebinding.
    """
    too_large = f"Attachment is larger than {max_bytes // (1024 * 1024)} MB"
    try:
        for _ in range(MAX_ATTACHMENT_REDIRECTS + 1):
            _check_attachment_url(url)
            with requests.get(url, timeout=60, stream=True, allow_redirects=False) as response:
                if response.is_redirect:
                    url = urljoin(url, response.headers["Location"])
                    continue
                response.raise_for_status()
                if int(response.headers.get("Content-Length") or 0) > max_bytes:
                    raise InvokeBadRequestError(too_large)
                data = bytearray()
                for chunk in response.iter_content(chunk_size=1024 * 1024):
                    data.extend(chunk)
                    if len(data) > max_bytes:
                        raise InvokeBadRequestError(too_large)
                return bytes(data)
    except InvokeBadRequestError:
        raise
    except Exception as ex:
        raise InvokeBadRequestError(
            f"Failed to fetch attachment from url {_redact_url(url)} ({type(ex).__name__})"
        ) from None
    raise InvokeBadRequestError(f"Attachment url {_redact_url(url)} redirected too many times")


def _fetch_claude_attachment(url: str) -> bytes:
    """Download a Claude attachment (20 MiB cap, Claude-flavored size message)."""
    try:
        return _fetch_attachment(url, CLAUDE_MAX_DOCUMENT_BYTES)
    except InvokeBadRequestError as ex:
        if "Attachment is larger than" in str(ex):
            raise InvokeBadRequestError(_document_too_large_message()) from ex
        raise


def _truncated_tool_call_message() -> str:
    return "Claude reached max_tokens in the middle of a tool call, increase max_tokens and try again"


def _document_too_large_message() -> str:
    return f"Document is larger than {CLAUDE_MAX_DOCUMENT_BYTES // (1024 * 1024)} MB, which Claude on Vertex AI cannot accept"


def _decode_text_document(raw: bytes) -> str:
    """Decode a text document, detecting non-UTF-8 encodings such as Shift_JIS instead of garbling them."""
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        pass
    match = charset_normalizer.from_bytes(raw).best()
    if match is None:
        raise InvokeBadRequestError("Could not detect the text encoding of the document")
    return str(match)


def _encode_tool_call_id(function_name: str, thought_signature: Optional[str]) -> str:
    """
    Encode function name and thought_signature into a single ToolCall.id string.
    This allows persisting the signature across requests since ToolCall.id is preserved by Dify.
    """
    if thought_signature:
        sig_b64 = base64.b64encode(thought_signature.encode()).decode()
        return f"{function_name}{SIGNATURE_SEPARATOR}{sig_b64}"
    return function_name


def _decode_tool_call_id(tool_call_id: str) -> tuple[str, Optional[str]]:
    """
    Decode ToolCall.id back into function name and thought_signature.
    Returns (function_name, signature) tuple. Signature may be None if not encoded.
    """
    if SIGNATURE_SEPARATOR in tool_call_id:
        parts = tool_call_id.split(SIGNATURE_SEPARATOR, 1)
        if len(parts) == 2:
            try:
                signature = base64.b64decode(parts[1]).decode()
                return parts[0], signature
            except Exception:
                pass
    return tool_call_id, None


def _normalize_mistral_tool_call_id(tool_call_id: Optional[str], fallback: str) -> str:
    """
    The mistralai-gcp SDK defaults an omitted ToolCall.id to the literal
    string "null" rather than None, so that sentinel must not be treated
    as a real id (it isn't unique and can't be matched back to a response).
    """
    if tool_call_id and tool_call_id != "null":
        return tool_call_id
    return fallback


def _extract_thought_signature(part) -> Optional[str]:
    """
    Best-effort extractor for Vertex AI thought signatures from a Part.
    Handles snake_case and camelCase, and tries dict/extraContent fallbacks.
    """
    # Direct attributes first
    sig = getattr(part, "thought_signature", None) or getattr(part, "thoughtSignature", None)
    if isinstance(sig, str) and sig:
        return sig
    # Try dict conversion if the SDK object supports it
    try:
        d = part.to_dict() if hasattr(part, "to_dict") else (getattr(part, "__dict__", {}) or {})
        if isinstance(d, dict):
            sig = d.get("thoughtSignature") or d.get("thought_signature")
            if not sig:
                extra = d.get("extraContent") or d.get("extra_content") or {}
                if isinstance(extra, dict):
                    g = extra.get("google")
                    if isinstance(g, dict):
                        sig = g.get("thought_signature")
            if isinstance(sig, str) and sig:
                return sig
    except Exception:
        pass
    return None


class VertexAiLargeLanguageModel(LargeLanguageModel):
    def _invoke(
        self,
        model: str,
        credentials: dict,
        prompt_messages: list[PromptMessage],
        model_parameters: dict,
        tools: Optional[list[PromptMessageTool]] = None,
        stop: Optional[list[str]] = None,
        stream: bool = True,
        user: Optional[str] = None,
    ) -> Union[LLMResult, Generator]:
        """
        Invoke large language model

        :param model: model name
        :param credentials: model credentials
        :param prompt_messages: prompt messages
        :param model_parameters: model parameters
        :param tools: tools for tool calling
        :param stop: stop words
        :param stream: is stream response
        :param user: unique user id
        :return: full response or stream response chunk generator result
        """
        route = _model_route(model)
        if route == "anthropic":
            return self._generate_anthropic(
                model, credentials, prompt_messages, model_parameters, tools, stop, stream, user
            )
        if route == "mistral":
            return self._generate_mistral(model, credentials, prompt_messages, model_parameters, tools, stop, stream, user)
        if route == "responses":
            return self._generate_muse_responses(
                model, credentials, prompt_messages, model_parameters, tools, stop, stream, user
            )
        return self._generate(model, credentials, prompt_messages, model_parameters, tools, stop, stream, user)

    def _generate_anthropic(
        self,
        model: str,
        credentials: dict,
        prompt_messages: list[PromptMessage],
        model_parameters: dict,
        tools: Optional[list[PromptMessageTool]] = None,
        stop: Optional[list[str]] = None,
        stream: bool = True,
        user: Optional[str] = None,
    ) -> Union[LLMResult, Generator]:
        """
        Invoke Anthropic large language model

        :param model: model name
        :param credentials: model credentials
        :param prompt_messages: prompt messages
        :param model_parameters: model parameters
        :param tools: tools for tool calling
        :param stop: stop words
        :param stream: is stream response
        :return: full response or stream response chunk generator result
        """
        service_account_info = decode_service_account_info(credentials)
        project_id = credentials["vertex_project_id"]
        SCOPES = ["https://www.googleapis.com/auth/cloud-platform"]
        token = ""
        # Optional credential fields left blank are not stored by Dify, so the key may be absent.
        vertex_anthropic_location = credentials.get("vertex_anthropic_location")
        vertex_location = credentials.get("vertex_location")
        if service_account_info:
            gcp_credentials = service_account.Credentials.from_service_account_info(service_account_info, scopes=SCOPES)
            gcp_credentials.refresh(google.auth.transport.requests.Request())
            token = gcp_credentials.token
        if _is_claude_model(model, CLAUDE_US_ONLY_MODELS):
            # Online availability is limited to us/eu/global; a configured
            # single-region location would fail opaquely upstream, so fail
            # closed with an explicit, actionable error instead.
            if vertex_anthropic_location:
                location = vertex_anthropic_location
            elif vertex_location:
                location = vertex_location
            else:
                location = "us"
            if location not in {"us", "eu", "global"}:
                raise InvokeBadRequestError(
                    f"{model} is not served online from location '{location}'. "
                    "It is available only from the us, eu and global endpoints. "
                    "Set vertex_anthropic_location (or vertex_location) to 'us', "
                    "'eu' or 'global'."
                )
        elif vertex_anthropic_location:
            location = vertex_anthropic_location
        elif vertex_location:
            # Legacy models (4.6 and earlier) keep the configured
            # location unvalidated: their online availability includes
            # single regions such as us-east5/europe-west1.
            location = vertex_location
        elif any(m in model for m in
                 ["opus", "claude-3-5-sonnet", "claude-3-7-sonnet", "claude-sonnet-4", "claude-haiku-4-5",
                  "claude-sonnet-4-5", "claude-opus-4-5", "claude-sonnet-4-6", "claude-opus-4-6"]):
            location = "us-east5"
        else:
            location = "us-central1"
        if token:
            client = AnthropicVertex(region=location, project_id=project_id, access_token=token)
        else:
            client = AnthropicVertex(region=location, project_id=project_id)
        request_kwargs = self._build_claude_request_kwargs(
            model, prompt_messages, model_parameters, tools, stop
        )
        if stream:
            response = client.messages.create(stream=True, **request_kwargs)
            return self._handle_claude_stream_response(model, credentials, response, prompt_messages)
        # The SDK refuses non-streaming requests with a large max_tokens (e.g. the
        # 128K default of recent models), so stream internally and collect the result.
        with client.messages.stream(**request_kwargs) as message_stream:
            response = message_stream.get_final_message()
        return self._handle_claude_response(model, credentials, response, prompt_messages)

    def _build_claude_request_kwargs(
        self,
        model: str,
        prompt_messages: list[PromptMessage],
        model_parameters: dict,
        tools: Optional[list[PromptMessageTool]] = None,
        stop: Optional[list[str]] = None,
    ) -> dict:
        """
        Build the Anthropic Messages API request for a Claude model on Vertex AI
        """
        request_kwargs: dict[str, Any] = {"model": model, **model_parameters}
        system, prompt_message_dicts = self._convert_claude_prompt_messages(prompt_messages)
        attachment_bytes = sum(
            len(block["source"]["data"])
            for message in prompt_message_dicts
            if isinstance(message["content"], list)
            for block in message["content"]
            if block["type"] in ("document", "image")
        )
        if attachment_bytes > CLAUDE_MAX_REQUEST_ATTACHMENT_BYTES:
            raise InvokeBadRequestError(
                f"Attachments in this conversation add up to more than "
                f"{CLAUDE_MAX_REQUEST_ATTACHMENT_BYTES // (1024 * 1024)} MB, which exceeds the Claude request limit"
            )
        request_kwargs["messages"] = prompt_message_dicts
        if system:
            request_kwargs["system"] = system
        if stop:
            request_kwargs["stop_sequences"] = stop
        if tools:
            request_kwargs["tools"] = self._convert_claude_tools(tools)
        if _is_claude_model(model, CLAUDE_ADAPTIVE_THINKING_DEFAULT_MODELS) and (
            tools
            or any(isinstance(message, ToolPromptMessage) for message in prompt_messages)
        ):
            # Disable thinking from the first tool-capable request so the
            # mode stays stable across the whole tool loop (changing
            # thinking.type mid-loop is not supported).
            request_kwargs["thinking"] = {"type": "disabled"}
        return request_kwargs

    def _convert_claude_tools(self, tools: list[PromptMessageTool]) -> list[dict]:
        """
        Convert PromptMessageTool list to Anthropic tool dicts
        """
        return [
            {
                "name": tool.name,
                "description": tool.description,
                "input_schema": tool.parameters or {"type": "object", "properties": {}},
            }
            for tool in tools
        ]

    def _handle_claude_response(
        self, model: str, credentials: dict, response: Message, prompt_messages: list[PromptMessage]
    ) -> LLMResult:
        """
        Handle llm chat response

        :param model: model name
        :param credentials: credentials
        :param response: response
        :param prompt_messages: prompt messages
        :return: full response chunk generator result
        """
        # Content can also hold thinking and tool_use blocks, so read text by block type.
        text = "".join(block.text for block in response.content if block.type == "text")
        tool_calls = [
            AssistantPromptMessage.ToolCall(
                id=block.id,
                type="function",
                function=AssistantPromptMessage.ToolCall.ToolCallFunction(
                    name=block.name, arguments=json.dumps(block.input)
                ),
            )
            for block in response.content
            if block.type == "tool_use"
        ]
        if tool_calls and response.stop_reason == "max_tokens":
            raise InvokeBadRequestError(_truncated_tool_call_message())
        assistant_prompt_message = AssistantPromptMessage(content=text, tool_calls=tool_calls)
        if response.usage:
            prompt_tokens = response.usage.input_tokens
            completion_tokens = response.usage.output_tokens
        else:
            prompt_tokens = self.get_num_tokens(model, credentials, prompt_messages)
            completion_tokens = self.get_num_tokens(model, credentials, [assistant_prompt_message])
        usage = self._calc_response_usage(model, credentials, prompt_tokens, completion_tokens)
        response = LLMResult(
            model=response.model, prompt_messages=prompt_messages, message=assistant_prompt_message, usage=usage
        )
        return response

    def _handle_claude_stream_response(
        self, model: str, credentials: dict, response: Stream[MessageStreamEvent], prompt_messages: list[PromptMessage]
    ) -> Generator:
        """
        Handle llm chat stream response

        Tool input JSON fragments are buffered per content block and only surfaced
        as complete ToolCall objects in the terminating chunk. Thinking and
        signature deltas are skipped.

        :param model: model name
        :param credentials: credentials
        :param response: response
        :param prompt_messages: prompt messages
        :return: full response or stream response chunk generator result
        """
        try:
            return_model = None
            input_tokens = 0
            output_tokens = 0
            finish_reason = None
            index = 0
            tool_call_accumulator: dict[int, dict] = {}
            for chunk in response:
                if isinstance(chunk, MessageStartEvent):
                    return_model = chunk.message.model
                    input_tokens = chunk.message.usage.input_tokens
                elif isinstance(chunk, MessageDeltaEvent):
                    output_tokens = chunk.usage.output_tokens
                    finish_reason = chunk.delta.stop_reason
                elif isinstance(chunk, ContentBlockStartEvent):
                    if chunk.content_block.type == "tool_use":
                        tool_call_accumulator[chunk.index] = {
                            "id": chunk.content_block.id,
                            "name": chunk.content_block.name,
                            "arguments": "",
                        }
                elif isinstance(chunk, MessageStopEvent):
                    # A tool_use cut off by max_tokens carries partial JSON that Dify can't parse.
                    if tool_call_accumulator and finish_reason == "max_tokens":
                        raise InvokeBadRequestError(_truncated_tool_call_message())
                    tool_calls = [
                        AssistantPromptMessage.ToolCall(
                            id=slot["id"],
                            type="function",
                            function=AssistantPromptMessage.ToolCall.ToolCallFunction(
                                name=slot["name"], arguments=slot["arguments"] or "{}"
                            ),
                        )
                        for slot in tool_call_accumulator.values()
                    ]
                    usage = self._calc_response_usage(model, credentials, input_tokens, output_tokens)
                    yield LLMResultChunk(
                        model=return_model,
                        prompt_messages=prompt_messages,
                        delta=LLMResultChunkDelta(
                            index=index + 1,
                            message=AssistantPromptMessage(content="", tool_calls=tool_calls),
                            finish_reason=finish_reason,
                            usage=usage,
                        ),
                    )
                elif isinstance(chunk, ContentBlockDeltaEvent):
                    if chunk.delta.type == "input_json_delta":
                        if chunk.index in tool_call_accumulator:
                            tool_call_accumulator[chunk.index]["arguments"] += chunk.delta.partial_json
                        continue
                    if chunk.delta.type != "text_delta":
                        continue
                    chunk_text = chunk.delta.text or ""
                    assistant_prompt_message = AssistantPromptMessage(content=chunk_text)
                    index = chunk.index
                    yield LLMResultChunk(
                        model=model,
                        prompt_messages=prompt_messages,
                        delta=LLMResultChunkDelta(index=index, message=assistant_prompt_message),
                    )
        except InvokeError:
            raise
        except Exception as ex:
            # Map mid-stream API errors (rate limits, overload, ...) to their Dify error types.
            raise self._transform_invoke_error(ex) from ex

    def _convert_claude_prompt_messages(self, prompt_messages: list[PromptMessage]) -> tuple[str, list[dict]]:
        """
        Convert prompt messages to dict list and system
        """
        system = ""
        first_loop = True
        for message in prompt_messages:
            if isinstance(message, SystemPromptMessage):
                # Content may be a list of blocks; never mutate the caller's
                # message object — accumulate into a local instead.
                if isinstance(message.content, str):
                    system_text = message.content.strip()
                else:
                    system_text = "".join(
                        content.data
                        for content in message.content
                        if isinstance(content, TextPromptMessageContent)
                    )
                if first_loop:
                    system = system_text
                    first_loop = False
                else:
                    system += "\n"
                    system += system_text
        last_user_message = next(
            (message for message in reversed(prompt_messages) if isinstance(message, UserPromptMessage)), None
        )
        prompt_message_dicts = []
        for message in prompt_messages:
            if isinstance(message, SystemPromptMessage):
                continue
            # The API rejects empty assistant turns (e.g. an earlier answer that held only thinking).
            if isinstance(message, AssistantPromptMessage) and not message.content and not message.tool_calls:
                continue
            message_dict = self._convert_claude_prompt_message_to_dict(
                message, is_last_user_message=message is last_user_message
            )
            if message_dict["content"] == []:
                continue
            # Results of parallel tool calls must share a single user turn.
            if (
                isinstance(message, ToolPromptMessage)
                and prompt_message_dicts
                and prompt_message_dicts[-1]["role"] == "user"
                and isinstance(prompt_message_dicts[-1]["content"], list)
                and prompt_message_dicts[-1]["content"]
                and all(block["type"] == "tool_result" for block in prompt_message_dicts[-1]["content"])
            ):
                prompt_message_dicts[-1]["content"].extend(message_dict["content"])
            else:
                prompt_message_dicts.append(message_dict)
        return (system, prompt_message_dicts)

    def _convert_claude_prompt_message_to_dict(self, message: PromptMessage, is_last_user_message: bool = False) -> dict:
        """
        Convert PromptMessage to dict

        :param is_last_user_message: whether an unsupported document should fail the request
            instead of being replaced by a placeholder (as it is in earlier turns)
        """
        if isinstance(message, UserPromptMessage):
            message = cast(UserPromptMessage, message)
            if isinstance(message.content, str):
                message_dict = {"role": "user", "content": message.content}
            else:
                sub_messages = []
                for message_content in message.content:
                    if message_content.type == PromptMessageContentType.TEXT:
                        message_content = cast(TextPromptMessageContent, message_content)
                        # Empty text blocks are rejected by the API (e.g. a file sent with an empty query).
                        if message_content.data:
                            sub_messages.append({"type": "text", "text": message_content.data})
                    elif message_content.type == PromptMessageContentType.IMAGE:
                        message_content = cast(ImagePromptMessageContent, message_content)
                        if not message_content.data.startswith("data:"):
                            image_content = _fetch_claude_attachment(message_content.data)
                            try:
                                with Image.open(io.BytesIO(image_content)) as img:
                                    mime_type = f"image/{img.format.lower()}"
                            except Exception as ex:
                                raise InvokeBadRequestError(
                                    f"Failed to read image from url {_redact_url(message_content.data)}, {ex}"
                                )
                            base64_data = base64.b64encode(image_content).decode("utf-8")
                        else:
                            data_split = message_content.data.split(";base64,")
                            mime_type = data_split[0].replace("data:", "")
                            base64_data = data_split[1]
                        if mime_type not in {"image/jpeg", "image/png", "image/gif", "image/webp"}:
                            raise ValueError(
                                f"Unsupported image type {mime_type}, only support image/jpeg, image/png, image/gif, and image/webp"
                            )
                        sub_message_dict = {
                            "type": "image",
                            "source": {"type": "base64", "media_type": mime_type, "data": base64_data},
                        }
                        sub_messages.append(sub_message_dict)
                    elif message_content.type == PromptMessageContentType.DOCUMENT:
                        sub_messages.append(
                            self._convert_claude_document(
                                cast(DocumentPromptMessageContent, message_content), is_last_user_message
                            )
                        )
                message_dict = {"role": "user", "content": sub_messages}
        elif isinstance(message, AssistantPromptMessage):
            message = cast(AssistantPromptMessage, message)
            if message.tool_calls:
                content = []
                if message.content:
                    content.append({"type": "text", "text": message.content})
                for tool_call in message.tool_calls:
                    content.append(
                        {
                            "type": "tool_use",
                            "id": tool_call.id,
                            "name": tool_call.function.name,
                            "input": _parse_claude_tool_input(tool_call.function.arguments),
                        }
                    )
                message_dict = {"role": "assistant", "content": content}
            else:
                message_dict = {"role": "assistant", "content": message.content}
        elif isinstance(message, SystemPromptMessage):
            message = cast(SystemPromptMessage, message)
            message_dict = {"role": "system", "content": message.content}
        elif isinstance(message, ToolPromptMessage):
            message = cast(ToolPromptMessage, message)
            tool_content = message.content
            if isinstance(tool_content, list):
                tool_content = "".join(
                    c.data for c in tool_content if c.type == PromptMessageContentType.TEXT
                )
            message_dict = {
                "role": "user",
                "content": [
                    {"type": "tool_result", "tool_use_id": message.tool_call_id, "content": tool_content or ""}
                ],
            }
        else:
            raise ValueError(f"Got unknown type {message}")
        return message_dict

    def _convert_claude_document(self, content: DocumentPromptMessageContent, is_last_user_message: bool) -> dict:
        """
        Convert a document attachment to an Anthropic document block

        Claude accepts PDF and plain-text documents. Other formats raise in the
        latest user turn and become a placeholder in earlier turns, so an old
        attachment does not break the rest of the conversation.
        """
        mime_type = content.mime_type
        if mime_type != "application/pdf" and not mime_type.startswith("text/"):
            if is_last_user_message:
                raise InvokeBadRequestError(
                    f"Unsupported document type {mime_type}, only support application/pdf and text/* documents"
                )
            return {"type": "text", "text": f"[Unsupported document: {content.filename or 'document'} ({mime_type})]"}

        if content.base64_data:
            # Check the size before decoding to avoid holding an oversized copy in memory.
            if len(content.base64_data) * 3 // 4 > CLAUDE_MAX_DOCUMENT_BYTES:
                raise InvokeBadRequestError(_document_too_large_message())
            try:
                raw = base64.b64decode(content.base64_data, validate=True)
            except binascii.Error as ex:
                raise InvokeBadRequestError(f"Invalid base64 data for document {content.filename or ''}, {ex}")
        else:
            raw = _fetch_claude_attachment(content.url)

        if mime_type == "application/pdf":
            source = {"type": "base64", "media_type": mime_type, "data": base64.b64encode(raw).decode("utf-8")}
        else:
            source = {"type": "text", "media_type": "text/plain", "data": _decode_text_document(raw)}
        document = {"type": "document", "source": source}
        if content.filename:
            document["title"] = content.filename
        return document

    def _generate_mistral(
        self,
        model: str,
        credentials: dict,
        prompt_messages: list[PromptMessage],
        model_parameters: dict,
        tools: Optional[list[PromptMessageTool]] = None,
        stop: Optional[list[str]] = None,
        stream: bool = True,
        user: Optional[str] = None,
    ) -> Union[LLMResult, Generator]:
        """
        Invoke Mistral AI large language model, served through Vertex AI Model Garden

        :param model: model name
        :param credentials: model credentials
        :param prompt_messages: prompt messages
        :param model_parameters: model parameters
        :param tools: tools for tool calling
        :param stop: stop words
        :param stream: is stream response
        :param user: unique user id
        :return: full response or stream response chunk generator result
        """
        service_account_info = decode_service_account_info(credentials)
        project_id = credentials["vertex_project_id"]
        SCOPES = ["https://www.googleapis.com/auth/cloud-platform"]
        token = None
        if service_account_info:
            gcp_credentials = service_account.Credentials.from_service_account_info(service_account_info, scopes=SCOPES)
            gcp_credentials.refresh(google.auth.transport.requests.Request())
            token = gcp_credentials.token
        vertex_mistral_location = credentials.get("vertex_mistral_location")
        vertex_location = credentials.get("vertex_location")
        if vertex_mistral_location:
            location = vertex_mistral_location
        elif vertex_location in MISTRAL_SUPPORTED_REGIONS:
            location = vertex_location
        else:
            location = "us-central1"
        client = MistralGCP(project_id=project_id, region=location, access_token=token)

        request_kwargs: dict[str, Any] = {
            "model": model,
            "messages": self._convert_mistral_prompt_messages(prompt_messages),
        }
        if tools:
            request_kwargs["tools"] = self._convert_mistral_tools(tools)
        if stop:
            request_kwargs["stop"] = stop
        for key, value in model_parameters.items():
            if value is not None:
                request_kwargs[key] = value

        if stream:
            response = client.chat.stream(**request_kwargs)
            return self._handle_mistral_stream_response(model, credentials, response, prompt_messages)
        response = client.chat.complete(**request_kwargs)
        return self._handle_mistral_response(model, credentials, response, prompt_messages)

    def _convert_mistral_prompt_messages(self, prompt_messages: list[PromptMessage]) -> list[dict]:
        """
        Convert PromptMessage list to Mistral chat completion message dicts
        """
        return [self._convert_mistral_prompt_message_to_dict(message) for message in prompt_messages]

    def _convert_mistral_prompt_message_to_dict(self, message: PromptMessage) -> dict:
        """
        Convert a single PromptMessage to a Mistral chat completion message dict
        """
        if isinstance(message, UserPromptMessage):
            message = cast(UserPromptMessage, message)
            if isinstance(message.content, str):
                return {"role": "user", "content": message.content}
            sub_messages = []
            for message_content in message.content:
                if message_content.type == PromptMessageContentType.TEXT:
                    message_content = cast(TextPromptMessageContent, message_content)
                    sub_messages.append({"type": "text", "text": message_content.data})
                elif message_content.type == PromptMessageContentType.IMAGE:
                    message_content = cast(ImagePromptMessageContent, message_content)
                    url = message_content.data or message_content.url or ""
                    if message_content.base64_data:
                        mime_type = message_content.mime_type or f"image/{message_content.format.lower()}"
                        url = f"data:{mime_type};base64,{message_content.base64_data}"
                    sub_messages.append({"type": "image_url", "image_url": {"url": url}})
                elif message_content.type in (
                    PromptMessageContentType.DOCUMENT,
                    PromptMessageContentType.AUDIO,
                    PromptMessageContentType.VIDEO,
                ):
                    # Never drop attachments silently: the model would answer
                    # without the file the user actually sent.
                    raise InvokeBadRequestError(
                        f"Mistral on Vertex AI does not support {message_content.type.value} attachments"
                    )
            return {"role": "user", "content": sub_messages}
        elif isinstance(message, AssistantPromptMessage):
            message = cast(AssistantPromptMessage, message)
            message_dict: dict[str, Any] = {"role": "assistant", "content": message.content or ""}
            if message.tool_calls:
                message_dict["tool_calls"] = [
                    {
                        "id": tool_call.id,
                        "type": "function",
                        "function": {"name": tool_call.function.name, "arguments": tool_call.function.arguments},
                    }
                    for tool_call in message.tool_calls
                ]
            return message_dict
        elif isinstance(message, SystemPromptMessage):
            message = cast(SystemPromptMessage, message)
            return {"role": "system", "content": message.content}
        elif isinstance(message, ToolPromptMessage):
            message = cast(ToolPromptMessage, message)
            tool_content = message.content
            if isinstance(tool_content, list):
                tool_content = "".join(
                    c.data for c in tool_content if c.type == PromptMessageContentType.TEXT
                )
            return {"role": "tool", "content": tool_content, "tool_call_id": message.tool_call_id, "name": message.name}
        else:
            raise ValueError(f"Got unknown type {message}")

    def _convert_mistral_tools(self, tools: list[PromptMessageTool]) -> list[dict]:
        """
        Convert PromptMessageTool list to Mistral tool dicts
        """
        return [
            {
                "type": "function",
                "function": {
                    "name": tool.name,
                    "description": tool.description,
                    "parameters": tool.parameters,
                },
            }
            for tool in tools
        ]

    def _handle_mistral_response(
        self, model: str, credentials: dict, response: Any, prompt_messages: list[PromptMessage]
    ) -> LLMResult:
        """
        Handle Mistral chat completion response

        :param model: model name
        :param credentials: credentials
        :param response: response
        :param prompt_messages: prompt messages
        :return: full response chunk generator result
        """
        choice = response.choices[0]
        assistant_message = choice.message
        content = assistant_message.content
        if isinstance(content, list):
            content = "".join(chunk.text for chunk in content if getattr(chunk, "type", None) == "text")

        tool_calls = []
        if assistant_message.tool_calls:
            for tool_call in assistant_message.tool_calls:
                arguments = tool_call.function.arguments
                if isinstance(arguments, dict):
                    arguments = json.dumps(arguments)
                tool_calls.append(
                    AssistantPromptMessage.ToolCall(
                        id=_normalize_mistral_tool_call_id(tool_call.id, tool_call.function.name),
                        type="function",
                        function=AssistantPromptMessage.ToolCall.ToolCallFunction(
                            name=tool_call.function.name,
                            arguments=arguments,
                        ),
                    )
                )

        assistant_prompt_message = AssistantPromptMessage(content=content or "", tool_calls=tool_calls)

        usage_info = response.usage
        if usage_info:
            prompt_tokens = usage_info.prompt_tokens or 0
            completion_tokens = usage_info.completion_tokens or 0
        else:
            prompt_tokens = self.get_num_tokens(model, credentials, prompt_messages)
            completion_tokens = self.get_num_tokens(model, credentials, [assistant_prompt_message])
        usage = self._calc_response_usage(model, credentials, prompt_tokens, completion_tokens)
        return LLMResult(
            model=response.model, prompt_messages=prompt_messages, message=assistant_prompt_message, usage=usage
        )

    def _handle_mistral_stream_response(
        self, model: str, credentials: dict, response: Any, prompt_messages: list[PromptMessage]
    ) -> Generator:
        """
        Handle Mistral chat completion stream response

        Tool call argument fragments are buffered across chunks and only surfaced
        as complete ToolCall objects in the terminating chunk, since downstream
        consumers expect `function.arguments` to already be a full JSON string.

        :param model: model name
        :param credentials: credentials
        :param response: response stream
        :param prompt_messages: prompt messages
        :return: full response or stream response chunk generator result
        """
        try:
            return_model = model
            input_tokens = 0
            output_tokens = 0
            finish_reason = None
            index = 0
            tool_call_accumulator: dict[int, dict] = {}

            for event in response:
                chunk = event.data
                return_model = chunk.model or return_model
                if chunk.usage:
                    input_tokens = chunk.usage.prompt_tokens or input_tokens
                    output_tokens = chunk.usage.completion_tokens or output_tokens
                if not chunk.choices:
                    continue

                choice = chunk.choices[0]
                delta = choice.delta
                index = choice.index if choice.index is not None else index
                if choice.finish_reason:
                    finish_reason = choice.finish_reason

                if delta.tool_calls:
                    for tool_call in delta.tool_calls:
                        slot = tool_call_accumulator.setdefault(
                            tool_call.index or 0, {"id": "", "name": "", "arguments": ""}
                        )
                        slot["id"] = _normalize_mistral_tool_call_id(tool_call.id, slot["id"])
                        if tool_call.function:
                            if tool_call.function.name:
                                slot["name"] = tool_call.function.name
                            arguments = tool_call.function.arguments
                            if isinstance(arguments, dict):
                                arguments = json.dumps(arguments)
                            if arguments:
                                slot["arguments"] += arguments
                    continue

                delta_content = delta.content
                if isinstance(delta_content, list):
                    delta_content = "".join(c.text for c in delta_content if getattr(c, "type", None) == "text")
                if delta_content:
                    yield LLMResultChunk(
                        model=return_model,
                        prompt_messages=prompt_messages,
                        delta=LLMResultChunkDelta(
                            index=index, message=AssistantPromptMessage(content=delta_content)
                        ),
                    )

            tool_calls = [
                AssistantPromptMessage.ToolCall(
                    id=slot["id"] or slot["name"],
                    type="function",
                    function=AssistantPromptMessage.ToolCall.ToolCallFunction(
                        name=slot["name"],
                        arguments=slot["arguments"] or "{}",
                    ),
                )
                for slot in tool_call_accumulator.values()
            ]
            usage = self._calc_response_usage(model, credentials, input_tokens, output_tokens)
            yield LLMResultChunk(
                model=return_model,
                prompt_messages=prompt_messages,
                delta=LLMResultChunkDelta(
                    index=index + 1,
                    message=AssistantPromptMessage(content="", tool_calls=tool_calls),
                    finish_reason=finish_reason,
                    usage=usage,
                ),
            )
        except InvokeError:
            raise
        except Exception as ex:
            raise self._transform_invoke_error(ex) from ex

    def get_num_tokens(
        self,
        model: str,
        credentials: dict,
        prompt_messages: list[PromptMessage],
        tools: Optional[list[PromptMessageTool]] = None,
    ) -> int:
        """
        Get number of tokens for given prompt messages

        :param model: model name
        :param credentials: model credentials
        :param prompt_messages: prompt messages
        :param tools: tools for tool calling
        :return:md = gml.GenerativeModel(model)
        """
        prompt = self._convert_messages_to_prompt(prompt_messages)
        return self._get_num_tokens_by_gpt2(prompt)

    def _convert_messages_to_prompt(self, messages: list[PromptMessage]) -> str:
        """
        Format a list of messages into a full prompt for the Google model

        :param messages: List of PromptMessage to combine.
        :return: Combined string with necessary human_prompt and ai_prompt tags.
        """
        messages = messages.copy()
        text = "".join((self._convert_one_message_to_text(message) for message in messages))
        return text.rstrip()

    def _convert_tools_to_genai_tool(self, tools: list[PromptMessageTool]) -> types.Tool:
        """
        Convert tool messages to genai tools.

        Since google-genai 2.30 the SDK supports native JSON Schema through
        ``FunctionDeclaration.parameters_json_schema`` (mutually exclusive
        with ``parameters``). Passing the Dify tool's JSON Schema object
        through preserves the original parameter types (integer/number/
        boolean/array/object, nested items/properties, required, unions,
        ``$ref``) instead of coercing every property to a string, which the
        previous hand-rolled converter did. Tools without properties omit
        the schema entirely.
        """
        tool_declarations = []
        for tool_config in tools:
            parameters_input_dict = tool_config.parameters or {}
            raw_properties = parameters_input_dict.get("properties", {})
            has_properties = isinstance(raw_properties, Mapping) and any(
                isinstance(key, str) and isinstance(value, Mapping)
                for key, value in raw_properties.items()
            )

            function_declaration = types.FunctionDeclaration(
                name=tool_config.name,
                description=tool_config.description or tool_config.name or "",
                parameters_json_schema=parameters_input_dict if has_properties else None,
            )
            tool_declarations.append(function_declaration)

        return types.Tool(function_declarations=tool_declarations) if tool_declarations else None

    def validate_credentials(self, model: str, credentials: dict) -> None:
        """
        Validate model credentials

        :param model: model name
        :param credentials: model credentials
        :return:
        """
        try:
            # A user turn formats into non-empty content on every backend; a
            # system-only ping formats to empty contents/messages and 400s.
            # stream=False is required: the streaming path returns a lazy
            # generator that nobody iterates here, so no API call would happen.
            ping_message = UserPromptMessage(content="ping")
            route = _model_route(model)
            if route == "anthropic":
                self._generate_anthropic(model, credentials, [ping_message], {"max_tokens": 5}, stream=False)
            elif route == "mistral":
                self._generate_mistral(model, credentials, [ping_message], {"max_tokens": 5}, stream=False)
            elif route == "responses":
                self._generate_muse_responses(
                    model,
                    credentials,
                    [ping_message],
                    {"max_output_tokens": 16, "reasoning_effort": "minimal"},
                    stream=False,
                )
            else:
                self._generate(model, credentials, [ping_message], {"max_tokens_to_sample": 5}, stream=False)
        except Exception as ex:
            raise CredentialsValidateFailedError(str(ex))

    def _gemini_location(self, model: str, credentials: dict) -> str:
        if model in self._get_global_only_models(credentials):
            return "global"
        if model in GEMINI_4_MODELS:
            # Helium is served only from global/us (no eu multi-region).
            # Fail closed for other locations instead of silently routing
            # to global, whose endpoint provides no data-residency
            # guarantee; explicit opt-in remains available by listing the
            # model under Global-only Models (checked above).
            allowed = {"us", "global"} if model == "gemini-helium" else {"us", "eu"}
            location = credentials.get("vertex_location")
            if location not in allowed:
                if model == "gemini-helium":
                    raise InvokeBadRequestError(
                        f"Gemini Helium (gemini-helium) is not served in location '{location}'. "
                        "Helium is available only from the global and us endpoints, and the "
                        "global endpoint provides no data-residency or in-region processing "
                        "guarantee. Set the location to 'us' or 'global', or add gemini-helium "
                        "to Global-only Models to opt in to global routing."
                    )
                return "global"
        if "preview" in model:
            return "us-central1"
        return credentials["vertex_location"]

    def _get_global_only_models(self, credentials: dict) -> list[str]:
        if not "vertex_global_models" in credentials:
            return GLOBAL_ONLY_MODELS_DEFAULT
        if isinstance(credentials["vertex_global_models"], str):
            return [m.strip() for m in credentials["vertex_global_models"].split(",") if m.strip()]
        # Fallback to default if unsupported type
        return GLOBAL_ONLY_MODELS_DEFAULT

    @staticmethod
    def _set_image_config(
        *,
        config: types.GenerateContentConfig,
        model_parameters: Mapping[str, Any],
        model: str,
    ):
        if model not in IMAGE_GENERATION_MODELS:
            return

        aspect_ratio = model_parameters.get("aspect_ratio")
        if (
            not aspect_ratio
            or not isinstance(aspect_ratio, str)
            or aspect_ratio
            not in [
                "1:1",
                "2:3",
                "3:2",
                "3:4",
                "4:3",
                "4:5",
                "5:4",
                "9:16",
                "16:9",
                "21:9",
                "4:1",
                "1:4",
                "8:1",
                "1:8",
            ]
        ):
            aspect_ratio = None

        resolution = model_parameters.get("resolution")
        if (
            not resolution
            or not isinstance(resolution, str)
            or resolution not in ["512", "1K", "2K", "4K"]
        ):
            resolution = None

        config.image_config = types.ImageConfig(
            image_size=resolution, aspect_ratio=aspect_ratio
        )

    @staticmethod
    def _set_response_modalities(
        *, config: types.GenerateContentConfig, model_name: str
    ) -> None:
        if model_name in IMAGE_GENERATION_MODELS:
            config.response_modalities = [
                types.Modality.TEXT.value,
                types.Modality.IMAGE.value,
            ]

    def _generate(
        self,
        model: str,
        credentials: dict,
        prompt_messages: list[PromptMessage],
        model_parameters: dict,
        tools: Optional[list[PromptMessageTool]] = None,
        stop: Optional[list[str]] = None,
        stream: bool = True,
        user: Optional[str] = None,
    ) -> Union[LLMResult, Generator]:
        """
        Invoke large language model

        :param model: model name
        :param credentials: credentials kwargs
        :param prompt_messages: prompt messages
        :param model_parameters: model parameters
        :param stop: stop words
        :param stream: is stream response
        :param user: unique user id
        :return: full response or stream response chunk generator result
        """
        config_kwargs = model_parameters.copy()
        if model in NO_SAMPLING_MODELS:
            # Thinking-level models (Gemini 3.8/4) and Nano Banana 2.1/3 use
            # thinking levels instead of budgets or sampling controls;
            # sending sampling params (or a thinking budget) 400s upstream.
            for unsupported in (
                "temperature", "top_p", "top_k", "frequency_penalty",
                "presence_penalty", "candidate_count", "thinking_budget",
            ):
                config_kwargs.pop(unsupported, None)
        if "max_tokens_to_sample" in config_kwargs:
            config_kwargs["max_output_tokens"] = config_kwargs.pop("max_tokens_to_sample")

        # parse config kwargs
        tools_config = []
        thinking_config = {}
        for field in list(config_kwargs):
            if field in ["include_thoughts", "thinking_budget", "thinking_level"]:
                thinking_config[field] = config_kwargs.pop(field)
            elif field in ["grounding_search", "grounding"]:
                if config_kwargs.pop(field, False):
                    tools_config.append(types.Tool(google_search=types.GoogleSearch()))
            elif field == "url_context":
                if config_kwargs.pop("url_context", False):
                    tools_config.append(types.Tool(url_context=types.UrlContext()))
            elif field == "code_execution":
                if config_kwargs.pop("code_execution", False):
                    tools_config.append(types.Tool(code_execution=types.ToolCodeExecution()))
            elif field in ["json_schema", "response_schema"]:
                schema = self._convert_schema_for_vertex(config_kwargs.pop(field))
                config_kwargs["response_schema"] = schema
                config_kwargs["response_mime_type"] = "application/json"
            elif field == "response_mime_type":
                config_kwargs["response_mime_type"] = config_kwargs.pop("response_mime_type")
            elif field in ["aspect_ratio", "resolution"]:
                config_kwargs.pop(field)
            elif field == "media_resolution":
                media_res = config_kwargs.pop("media_resolution")
                if media_res == "Default":
                    config_kwargs["media_resolution"] = types.MediaResolution.MEDIA_RESOLUTION_UNSPECIFIED
                elif media_res == "Low":
                    config_kwargs["media_resolution"] = types.MediaResolution.MEDIA_RESOLUTION_LOW
                elif media_res == "Medium":
                    config_kwargs["media_resolution"] = types.MediaResolution.MEDIA_RESOLUTION_MEDIUM
                elif media_res == "High":
                    config_kwargs["media_resolution"] = types.MediaResolution.MEDIA_RESOLUTION_HIGH
        if tools:
            tools_config.append(self._convert_tools_to_genai_tool(tools))

        # Build config
        # Some image models reject thinking levels/budgets but honor
        # include_thoughts (e.g. omitting intermediate thought parts);
        # preserve only that flag for them (Nano Banana 2.1 keeps full config).
        if model in IMAGE_MODELS_WITHOUT_THINKING_CONFIG:
            thinking_config = (
                {"include_thoughts": thinking_config["include_thoughts"]}
                if "include_thoughts" in thinking_config
                else {}
            )
        if thinking_config:
            thinking_level_str = thinking_config.get("thinking_level")
            if isinstance(thinking_level_str, str):
                # Build level_map dynamically to handle SDK version differences
                level_map = {}
                if hasattr(types.ThinkingLevel, "MINIMAL"):
                    level_map["Minimal"] = types.ThinkingLevel.MINIMAL
                if hasattr(types.ThinkingLevel, "LOW"):
                    level_map["Low"] = types.ThinkingLevel.LOW
                if hasattr(types.ThinkingLevel, "MEDIUM"):
                    level_map["Medium"] = types.ThinkingLevel.MEDIUM
                if hasattr(types.ThinkingLevel, "HIGH"):
                    level_map["High"] = types.ThinkingLevel.HIGH

                if thinking_level_str == "Xhigh" and model in GEMINI_4_XHIGH:
                    # The locked google-genai SDK has no XHIGH enum member
                    # (verified against its types.py). Set the documented
                    # thinkingLevel field on the wire via http_options
                    # extra_body, like the sibling gemini plugin.
                    config_kwargs["http_options"] = types.HttpOptions(
                        extra_body={
                            "generationConfig": {
                                "thinkingConfig": {"thinkingLevel": "XHIGH"}
                            }
                        }
                    )
                    thinking_config.pop("thinking_level", None)
                elif thinking_level_str in level_map:
                    thinking_config["thinking_level"] = level_map[thinking_level_str]
                else:
                    # Fallback: remove unsupported thinking_level
                    thinking_config.pop("thinking_level", None)

            # thinking_budget and thinking_level are mutually exclusive
            # Gemini 3/4 use thinking_level, older models use thinking_budget
            if "thinking_budget" in thinking_config and "thinking_level" in thinking_config:
                if model.startswith(THINKING_LEVEL_PREFIXES) or model in GEMINI_4_MODELS:
                    thinking_config.pop("thinking_budget", None)
                else:
                    thinking_config.pop("thinking_level", None)

            if thinking_config.get("include_thoughts", False) and \
                thinking_config.get("thinking_budget", 1) == 0:
                raise InvokeBadRequestError("Include Thoughts is only enabled when thinking budget is greater than 0.")
            # For models with thinking disabled by default, thinkingBudget must be set.
            # please refer to https://ai.google.dev/gemini-api/docs/thinking
            if thinking_config.get("include_thoughts", False) and \
                (model in DEFAULT_NO_THINKING_MODELS and "thinking_budget" not in thinking_config):
                raise InvokeBadRequestError(
                    f"The {model} does not enable thinking by default. Include Thoughts is only enabled when thinking budget is set.")
            config_kwargs["thinking_config"] = types.ThinkingConfig(**thinking_config)
        if tools_config:
            config_kwargs["tools"] = tools_config
        if stop:
            config_kwargs["stop_sequences"] = stop
        if system_instruction := self._get_system_instruction(prompt_messages=prompt_messages):
            config_kwargs["system_instruction"] = system_instruction

        # Optional: attach Dify app_id as Vertex AI labels for Cloud Billing.
        # Default disabled; opt-in via the enable_request_metadata credential.
        from ._labels import apply_dify_labels_if_enabled

        apply_dify_labels_if_enabled(config_kwargs, credentials)

        service_account_info = decode_service_account_info(credentials)
        project_id = credentials["vertex_project_id"]
        location = self._gemini_location(model, credentials)

        # Initialize GenAI client
        if service_account_info:
            SCOPES = [
                "https://www.googleapis.com/auth/cloud-platform",
                "https://www.googleapis.com/auth/generative-language"
            ]
            credential = service_account.Credentials.from_service_account_info(
                service_account_info,
                scopes=SCOPES
            )
            client = genai.Client(
                vertexai=True,
                project=project_id,
                location=location,
                credentials=credential
            )
        else:
            client = genai.Client(
                vertexai=True,
                project=project_id,
                location=location
            )

        # Process messages and build content
        contents = []

        for msg in prompt_messages:
            content = self._format_message_to_genai_content(msg)
            # Skip None values (e.g., SystemPromptMessage returns None)
            if content is None:
                continue
            # Merge consecutive messages from the same role
            if contents and contents[-1].get("role") == content.get("role"):
                # Merge parts from the same role
                contents[-1]["parts"].extend(content["parts"])
            else:
                contents.append(content)

        config = types.GenerateContentConfig(**config_kwargs)
        self._set_image_config(config=config, model_parameters=model_parameters, model=model)
        self._set_response_modalities(config=config, model_name=model)

        # Generate content
        if stream:
            response = client.models.generate_content_stream(
                model=model,
                contents=contents,
                config=config
            )
            return self._handle_generate_stream_response(model, credentials, response, prompt_messages,
                                                         system_instruction, client)
        else:
            response = client.models.generate_content(
                model=model,
                contents=contents,
                config=config
            )
            return self._handle_generate_response(model, credentials, response, prompt_messages)

    def _get_access_token(self, credentials: dict) -> str:
        """Return a Google OAuth access token for raw REST calls (Muse path).

        Uses the configured service-account key when present, otherwise
        Application Default Credentials. Tokens are refreshed only when the
        cached credentials are not currently valid.
        """
        scopes = ["https://www.googleapis.com/auth/cloud-platform"]
        service_account_info = decode_service_account_info(credentials)
        if service_account_info:
            gcp_credentials = service_account.Credentials.from_service_account_info(
                service_account_info, scopes=scopes
            )
        else:
            try:
                gcp_credentials, _ = google.auth.default(scopes=scopes)
            except Exception as ex:
                raise InvokeAuthorizationError(
                    f"Application Default Credentials error: {ex}"
                ) from ex
        if not getattr(gcp_credentials, "valid", False):
            try:
                gcp_credentials.refresh(google.auth.transport.requests.Request())
            except Exception as ex:
                # e.g. invalid_grant "account not found" when the configured
                # service account/key pair does not resolve at Google's token
                # endpoint. Surface it as an authorization problem with an
                # actionable hint instead of a raw RefreshError traceback.
                raise InvokeAuthorizationError(
                    f"Failed to refresh Google credentials: {ex}. "
                    "Check the service account key (or Application Default Credentials) "
                    "configured for this Vertex AI provider."
                ) from ex
        token = getattr(gcp_credentials, "token", None)
        if not token:
            raise InvokeAuthorizationError("Failed to obtain a Google access token")
        return token

    def _muse_image_url(self, content: Any) -> str:
        """Resolve an image block to an ``input_image`` URL for the Responses API."""
        if content.base64_data:
            mime_type = content.mime_type or (
                f"image/{content.format.lower()}" if getattr(content, "format", None) else "image/png"
            )
            return f"data:{mime_type};base64,{content.base64_data}"
        if getattr(content, "url", None):
            if content.url.startswith("data:"):
                return content.url
            raw = _fetch_attachment(content.url, GEMINI_MAX_INLINE_BYTES)
            mime_type = content.mime_type
            if not mime_type:
                try:
                    with Image.open(io.BytesIO(raw)) as img:
                        mime_type = f"image/{img.format.lower()}"
                except Exception as ex:
                    raise InvokeBadRequestError(
                        f"Failed to read image from url {_redact_url(content.url)}, {ex}"
                    ) from ex
            return f"data:{mime_type};base64,{base64.b64encode(raw).decode('utf-8')}"
        raise InvokeBadRequestError("Image attachment carries neither data nor url")

    @staticmethod
    def _muse_tool_calls_from_output(output_items: list[dict]) -> list[AssistantPromptMessage.ToolCall]:
        tool_calls = []
        for item in output_items:
            if item.get("type") != "function_call":
                continue
            name = str(item.get("name") or "")
            raw_arguments = item.get("arguments")
            arguments = (
                json.dumps(raw_arguments) if isinstance(raw_arguments, dict) else str(raw_arguments or "{}")
            )
            tool_calls.append(
                AssistantPromptMessage.ToolCall(
                    id=str(item.get("call_id") or item.get("id") or name),
                    type="function",
                    function=AssistantPromptMessage.ToolCall.ToolCallFunction(
                        name=name,
                        arguments=arguments,
                    ),
                )
            )
        return tool_calls

    def _generate_muse_responses(
        self,
        model: str,
        credentials: dict,
        prompt_messages: list[PromptMessage],
        model_parameters: dict,
        tools: Optional[list[PromptMessageTool]] = None,
        stop: Optional[list[str]] = None,
        stream: bool = True,
        user: Optional[str] = None,
    ) -> Union[LLMResult, Generator]:
        """Invoke a Meta Muse model via the Vertex Responses API.

        Muse models are managed APIs served statelessly at
        ``publishers/meta/v1/responses`` on the global endpoint; the
        configured Vertex location is intentionally ignored (global only).
        ``stop`` sequences are not supported by the Responses API and are
        not forwarded.
        """
        from ._muse_responses import build_request_payload, map_http_status_error

        project_id = credentials["vertex_project_id"]
        token = self._get_access_token(credentials)
        payload = build_request_payload(
            model=model,
            prompt_messages=prompt_messages,
            model_parameters=model_parameters,
            tools=tools,
            stream=stream,
            image_url_resolver=self._muse_image_url,
        )
        url = (
            f"https://aiplatform.googleapis.com/v1/projects/{project_id}"
            f"/locations/global/publishers/meta/v1/responses"
        )
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        }
        try:
            response = requests.post(url, json=payload, headers=headers, stream=True, timeout=600)
        except requests.RequestException as ex:
            raise InvokeConnectionError(f"[vertex_ai] Muse request connection failed: {ex}") from ex

        if response.status_code != 200:
            try:
                body = b"".join(response.iter_content(chunk_size=65536))[:65536]
            except Exception:
                body = b""
            response.close()
            raise map_http_status_error(response.status_code, body.decode("utf-8", errors="ignore"))

        if stream:
            return self._handle_muse_stream_response(model, credentials, response, prompt_messages)

        try:
            data = response.json()
        except ValueError as ex:
            raise InvokeError(f"[vertex_ai] Muse returned invalid JSON: {ex}") from ex
        finally:
            response.close()
        if not isinstance(data, dict):
            raise InvokeError("[vertex_ai] Muse returned a non-object response")
        return self._handle_muse_response(model, credentials, data, prompt_messages)

    def _handle_muse_response(
        self, model: str, credentials: dict, data: dict, prompt_messages: list[PromptMessage]
    ) -> LLMResult:
        """Build an LLMResult from a non-streaming Responses API payload."""
        from ._muse_responses import RESPONSES_OUTPUT_KEY, extract_output_text, map_failed_event_error

        status = str(data.get("status") or "")
        if status == "failed":
            # A failed response must never read as a successful answer (this
            # path also backs credential validation).
            raise map_failed_event_error(data.get("error"))

        output_items = data.get("output") or []
        if not isinstance(output_items, list):
            output_items = []
        if status == "incomplete":
            # Drop truncated function calls (partial arguments) from both
            # the result and the replay snapshot.
            output_items = [
                item
                for item in output_items
                if not (
                    isinstance(item, dict)
                    and item.get("type") == "function_call"
                    and item.get("status") not in (None, "completed")
                )
            ]
        text, summaries = extract_output_text(output_items)

        content = ""
        if summaries:
            content += "<think>\n\n" + "".join(summaries) + "\n\n</think>"
        content += text

        message = AssistantPromptMessage(
            content=content,
            tool_calls=self._muse_tool_calls_from_output(output_items),
            # Complete provider output (reasoning items included) for
            # stateless multi-turn replay on the next request.
            opaque_body={RESPONSES_OUTPUT_KEY: output_items} if output_items else None,
        )

        usage_data = data.get("usage")
        if isinstance(usage_data, dict) and usage_data:
            prompt_tokens = int(usage_data.get("input_tokens") or 0)
            completion_tokens = int(usage_data.get("output_tokens") or 0)
        else:
            prompt_tokens = self.get_num_tokens(model, credentials, prompt_messages)
            completion_tokens = self.get_num_tokens(model, credentials, [message])
        usage = self._calc_response_usage(model, credentials, prompt_tokens, completion_tokens)

        return LLMResult(
            model=str(data.get("model") or model),
            prompt_messages=prompt_messages,
            message=message,
            usage=usage,
        )

    def _handle_muse_stream_response(
        self, model: str, credentials: dict, response: Any, prompt_messages: list[PromptMessage]
    ) -> Generator:
        """Yield LLMResultChunks from a Muse Responses SSE stream.

        Reasoning summary deltas are wrapped in a single <think> block via an
        explicit state machine (open tag once, raw deltas, close tag at the
        first text/tool/terminal boundary) — never per-delta wrapping.
        """
        from ._muse_responses import (
            RESPONSES_OUTPUT_KEY,
            map_failed_event_error,
            parse_sse_events,
        )

        index = 0
        is_thinking = False
        yielded_any = False
        terminal_yielded = False
        tool_accumulator: dict[Any, dict[str, str]] = {}

        def make_chunk(
            content: str = "",
            tool_calls: Optional[list[AssistantPromptMessage.ToolCall]] = None,
            finish_reason: Optional[str] = None,
            usage: Any = None,
            opaque_body: Any = None,
        ) -> LLMResultChunk:
            nonlocal index
            chunk = LLMResultChunk(
                model=model,
                prompt_messages=prompt_messages,
                delta=LLMResultChunkDelta(
                    index=index,
                    message=AssistantPromptMessage(
                        content=content,
                        tool_calls=tool_calls or [],
                        opaque_body=opaque_body,
                    ),
                    finish_reason=finish_reason,
                    usage=usage,
                ),
            )
            index += 1
            return chunk

        try:
            for event in parse_sse_events(response.iter_lines(decode_unicode=False)):
                event_type = str(event.get("type") or "")

                if event_type == "response.reasoning_summary_text.delta":
                    delta_text = str(event.get("delta") or "")
                    if not delta_text:
                        continue
                    if not is_thinking:
                        is_thinking = True
                        yielded_any = True
                        yield make_chunk(content="<think>\n\n" + delta_text)
                    else:
                        yielded_any = True
                        yield make_chunk(content=delta_text)
                    continue

                if event_type in ("response.output_text.delta", "response.refusal.delta"):
                    delta_text = str(event.get("delta") or "")
                    if not delta_text:
                        continue
                    if is_thinking:
                        is_thinking = False
                        yielded_any = True
                        yield make_chunk(content="\n\n</think>")
                    yielded_any = True
                    yield make_chunk(content=delta_text)
                    continue

                if event_type == "response.output_item.added":
                    item = event.get("item") or {}
                    if isinstance(item, dict) and item.get("type") == "function_call":
                        output_index = event.get("output_index")
                        tool_accumulator[output_index] = {
                            "call_id": str(item.get("call_id") or item.get("id") or ""),
                            "name": str(item.get("name") or ""),
                            "arguments": str(item.get("arguments") or ""),
                        }
                    continue

                if event_type == "response.function_call_arguments.delta":
                    output_index = event.get("output_index")
                    slot = tool_accumulator.setdefault(
                        output_index, {"call_id": "", "name": "", "arguments": ""}
                    )
                    slot["arguments"] += str(event.get("delta") or "")
                    continue

                if event_type == "response.output_item.done":
                    item = event.get("item") or {}
                    if isinstance(item, dict) and item.get("type") == "function_call":
                        output_index = event.get("output_index")
                        slot = tool_accumulator.setdefault(
                            output_index, {"call_id": "", "name": "", "arguments": ""}
                        )
                        # The done item is authoritative over accumulated deltas.
                        slot["call_id"] = str(item.get("call_id") or item.get("id") or slot["call_id"])
                        slot["name"] = str(item.get("name") or slot["name"])
                        if item.get("arguments"):
                            slot["arguments"] = str(item["arguments"])
                    continue

                if event_type in ("response.completed", "response.incomplete"):
                    terminal = event.get("response") or {}
                    if not isinstance(terminal, dict):
                        terminal = {}
                    output_items = terminal.get("output") or []
                    if not isinstance(output_items, list):
                        output_items = []
                    if event_type == "response.incomplete":
                        # Never emit or replay truncated function calls: a
                        # call cut off by max_output_tokens carries partial
                        # arguments that must not execute (or persist).
                        output_items = [
                            item
                            for item in output_items
                            if not (
                                isinstance(item, dict)
                                and item.get("type") == "function_call"
                                and item.get("status") not in (None, "completed")
                            )
                        ]
                    # Prefer the completed snapshot for tool calls; fall back
                    # to the streamed accumulator when it is missing/empty.
                    tool_calls = self._muse_tool_calls_from_output(output_items)
                    if not tool_calls and tool_accumulator and event_type == "response.completed":
                        tool_calls = [
                            AssistantPromptMessage.ToolCall(
                                id=slot["call_id"] or slot["name"],
                                type="function",
                                function=AssistantPromptMessage.ToolCall.ToolCallFunction(
                                    name=slot["name"],
                                    arguments=slot["arguments"] or "{}",
                                ),
                            )
                            for slot in tool_accumulator.values()
                        ]
                    usage_data = terminal.get("usage") or {}
                    if isinstance(usage_data, dict) and usage_data:
                        prompt_tokens = int(usage_data.get("input_tokens") or 0)
                        completion_tokens = int(usage_data.get("output_tokens") or 0)
                    else:
                        prompt_tokens = self.get_num_tokens(model, credentials, prompt_messages)
                        completion_tokens = 0
                    usage = self._calc_response_usage(model, credentials, prompt_tokens, completion_tokens)
                    if event_type == "response.incomplete":
                        finish_reason: Optional[str] = "length"
                    elif tool_calls:
                        finish_reason = "tool_calls"
                    else:
                        finish_reason = "stop"
                    closing = "\n\n</think>" if is_thinking else ""
                    is_thinking = False
                    yielded_any = True
                    terminal_yielded = True
                    yield make_chunk(
                        content=closing,
                        tool_calls=tool_calls,
                        finish_reason=finish_reason,
                        usage=usage,
                        opaque_body={RESPONSES_OUTPUT_KEY: output_items} if output_items else None,
                    )
                    continue

                if event_type == "response.failed":
                    terminal = event.get("response") or {}
                    raise map_failed_event_error(
                        terminal.get("error") if isinstance(terminal, dict) else None
                    )

                if event_type in ("response.error", "error"):
                    raise map_failed_event_error(event.get("error") or event)
                # All other events (created/in_progress/deltas for parts we
                # do not surface) are intentionally ignored.
        except InvokeError:
            raise
        except requests.RequestException as ex:
            raise InvokeConnectionError(f"[vertex_ai] Muse stream connection failed: {ex}") from ex
        finally:
            response.close()

        if terminal_yielded:
            return
        if not yielded_any:
            raise InvokeServerUnavailableError("[vertex_ai] Muse stream ended without a response")

        # Abnormal termination after content was delivered: emit a terminal
        # chunk so downstream consumers still receive finish + usage signals.
        usage = self._calc_response_usage(model, credentials, 0, 0)
        yield make_chunk(
            content="\n\n</think>" if is_thinking else "",
            finish_reason=None,
            usage=usage,
        )

    @staticmethod
    def _calculate_tokens_from_usage_metadata(
        usage_metadata: types.GenerateContentResponseUsageMetadata | None,
    ) -> tuple[int, int]:
        """
        Extract prompt and completion token counts from Google's response
        ``usage_metadata`` so we report what Google actually billed instead of
        a local GPT-2 estimate.

        Uses ``prompt_token_count`` directly: on a cache hit this includes
        cached tokens while a per-modality sum over ``prompt_tokens_details``
        would silently miss them. ``prompt_token_count`` is also already
        forward-compatible with new modalities Google may add.

        ``completion_tokens`` is ``candidates_token_count + thoughts_token_count``
        because Vertex bills these as two separate SKUs (e.g.
        ``Gemini 2.5 Flash Lite Text Output`` vs
        ``Gemini 2.5 Flash Lite Thinking Text Output``); dropping
        ``thoughts_token_count`` would under-report by ~50% on thinking-enabled
        requests. ``tool_use_prompt_token_count`` is intentionally not summed
        here, matching the sibling ``langgenius/gemini`` helper.

        Returns ``(0, 0)`` if the metadata is missing; callers should branch on
        ``usage_metadata is None`` (not on a zero return) before deciding
        whether to fall back to ``get_num_tokens``.
        """
        if not usage_metadata:
            return 0, 0

        prompt_tokens = getattr(usage_metadata, "prompt_token_count", 0) or 0
        candidates_token_count = getattr(usage_metadata, "candidates_token_count", 0) or 0
        thoughts_token_count = getattr(usage_metadata, "thoughts_token_count", 0) or 0
        completion_tokens = candidates_token_count + thoughts_token_count

        return prompt_tokens, completion_tokens

    def _gemini_usage(
        self, model: str, credentials: dict, response: types.GenerateContentResponse,
        prompt_messages: list[PromptMessage], assistant: AssistantPromptMessage,
    ) -> LLMUsage:
        # Prefer reported counts, including zero. Local estimates can overcount inline media.
        metadata = getattr(response, "usage_metadata", None)
        if metadata is not None:
            prompt, completion = self._calculate_tokens_from_usage_metadata(metadata)
        else:
            prompt = self.get_num_tokens(model, credentials, prompt_messages)
            completion = self.get_num_tokens(model, credentials, [assistant])
        usage = self._calc_response_usage(model, credentials, prompt, completion)
        return self._apply_gemini4_usage_adjustment(usage, model, credentials, metadata)

    def _apply_gemini4_usage_adjustment(
        self, usage: LLMUsage, model: str, credentials: dict, metadata: Any
    ) -> LLMUsage:
        # https://cloud.google.com/model-garden/pricing
        # Regional rates are 10% higher. Cache reads cost 5% of the input rate.
        if model in GEMINI_4_MODELS:
            if self._gemini_location(model, credentials) != "global":
                usage.prompt_unit_price *= Decimal("1.1")
                usage.completion_unit_price *= Decimal("1.1")
                usage.prompt_price *= Decimal("1.1")
                usage.completion_price *= Decimal("1.1")
            cached = getattr(metadata, "cached_content_token_count", None) or 0
            usage.prompt_price -= cached * usage.prompt_unit_price * usage.prompt_price_unit * Decimal("0.95")
            usage.total_price = usage.prompt_price + usage.completion_price
        return usage

    def _handle_generate_response(
        self, model: str, credentials: dict, response: types.GenerateContentResponse,
        prompt_messages: list[PromptMessage]
    ) -> LLMResult:
        """
        Handle llm response

        :param model: model name
        :param credentials: credentials
        :param response: response
        :param prompt_messages: prompt messages
        :return: llm response
        """
        assistant_prompt_message = AssistantPromptMessage(content="", tool_calls=[])
        is_thinking = False
        # Access the first candidate and its content parts
        if not response.candidates:
            # A blocked prompt (SAFETY/blocklist/...) returns no candidates;
            # surface it instead of an empty answer.
            prompt_feedback = getattr(response, "prompt_feedback", None)
            block_reason = getattr(prompt_feedback, "block_reason", None)
            if block_reason:
                raise InvokeBadRequestError(f"Gemini blocked the prompt: {block_reason}")
            raise InvokeBadRequestError("Gemini returned an empty response (no candidates)")
        if response.candidates and len(response.candidates) > 0:
            candidate = response.candidates[0]
            if candidate.content and candidate.content.parts:
                for part in candidate.content.parts:
                    # Check for function call
                    if hasattr(part, 'function_call') and part.function_call:
                        # Close an open think block before the tool call, or
                        # the tag leaks unclosed into the stored history.
                        if is_thinking:
                            if isinstance(assistant_prompt_message.content, list):
                                assistant_prompt_message.content.append(
                                    TextPromptMessageContent(data="\n\n</think>")
                                )
                            else:
                                assistant_prompt_message.content += "\n\n</think>"
                            is_thinking = False
                        # Extract thought_signature and encode it into the ToolCall.id
                        # This allows the signature to persist across requests
                        sig = _extract_thought_signature(part)
                        func_name = part.function_call.name
                        tool_call_id = _encode_tool_call_id(func_name, sig)

                        tool_call = AssistantPromptMessage.ToolCall(
                            id=tool_call_id,
                            type="function",
                            function=AssistantPromptMessage.ToolCall.ToolCallFunction(
                                name=func_name,
                                arguments=json.dumps(dict(part.function_call.args)) if hasattr(part.function_call,
                                                                                               'args') else "{}",
                            ),
                        )
                        assistant_prompt_message.tool_calls.append(tool_call)
                    # Check for inline_data (image)
                    elif hasattr(part, 'inline_data') and part.inline_data:
                        inline_data = part.inline_data
                        mime_type = inline_data.mime_type
                        data = inline_data.data
                        # Thought-marked image parts are intermediate drafts,
                        # not final output images: never surface them as such.
                        if mime_type and data and mime_type.startswith("image/") and not part.thought:
                            mime_subtype = mime_type.split("/", maxsplit=1)[-1]
                            # Switch to list content for image responses
                            if isinstance(assistant_prompt_message.content, str):
                                text_so_far = assistant_prompt_message.content
                                content_list = []
                                if text_so_far:
                                    content_list.append(TextPromptMessageContent(data=text_so_far))
                                assistant_prompt_message.content = content_list
                            assistant_prompt_message.content.append(
                                ImagePromptMessageContent(
                                    format=mime_subtype,
                                    base64_data=base64.b64encode(data).decode(),
                                    mime_type=mime_type,
                                    detail=ImagePromptMessageContent.DETAIL.HIGH,
                                )
                            )
                    # Check for text
                    elif hasattr(part, 'text') and part.text:
                        if isinstance(assistant_prompt_message.content, list):
                            if part.thought is True and not is_thinking:
                                assistant_prompt_message.content.append(TextPromptMessageContent(data="<think>\n\n"))
                                is_thinking = True
                            elif not part.thought and is_thinking:
                                assistant_prompt_message.content.append(TextPromptMessageContent(data="\n\n</think>"))
                                is_thinking = False
                            assistant_prompt_message.content.append(TextPromptMessageContent(data=part.text))
                        else:
                            if part.thought is True and not is_thinking:
                                assistant_prompt_message.content += "<think>\n\n"
                                is_thinking = True
                            elif not part.thought and is_thinking:
                                assistant_prompt_message.content += "\n\n</think>"
                                is_thinking = False
                            assistant_prompt_message.content += part.text

        # Force-close a think block still open at the end of the parts
        # (thought-only replies, thought followed by image/tool parts).
        if is_thinking:
            if isinstance(assistant_prompt_message.content, list):
                assistant_prompt_message.content.append(TextPromptMessageContent(data="\n\n</think>"))
            elif isinstance(assistant_prompt_message.content, str) and assistant_prompt_message.content:
                assistant_prompt_message.content += "\n\n</think>"

        usage = self._gemini_usage(model, credentials, response, prompt_messages, assistant_prompt_message)
        result = LLMResult(model=model, prompt_messages=prompt_messages, message=assistant_prompt_message, usage=usage)
        return result

    @staticmethod
    def _flatten_emitted_stream_messages(
        messages: list[AssistantPromptMessage],
    ) -> AssistantPromptMessage:
        # One cumulative assistant representation for token estimation:
        # passing streamed deltas as separate messages would repeat the
        # converter's "model:" framing per delta, and the converter ignores
        # tool_calls, so arguments are folded into the text as well.
        text_parts: list[str] = []
        tool_calls: list[AssistantPromptMessage.ToolCall] = []
        for message in messages:
            if isinstance(message.content, str):
                text_parts.append(message.content)
            elif isinstance(message.content, list):
                text_parts.extend(
                    item.data
                    for item in message.content
                    if item.type == PromptMessageContentType.TEXT
                )
            tool_calls.extend(message.tool_calls or [])
        content = "".join(text_parts)
        if tool_calls:
            content += "".join(
                f"{tool_call.function.name}{tool_call.function.arguments}" for tool_call in tool_calls
            )
        return AssistantPromptMessage(content=content, tool_calls=tool_calls)

    def _handle_generate_stream_response(
        self, model: str, credentials: dict, response: Generator, prompt_messages: list[PromptMessage],
        system_instruction: str,
        genai_client: genai.Client
    ) -> Generator:
        """
        Handle llm stream response

        :param model: model name
        :param credentials: credentials
        :param response: response stream generator
        :param prompt_messages: prompt messages
        :param system_instruction: system instruction
        :param genai_client: genai client to keep alive during streaming
        :return: llm response chunk generator result
        """
        # Keep a reference to the client to prevent it from being garbage collected
        # while the generator is still active
        _client_ref = genai_client
        index = -1
        is_first_gemini2_response = True
        is_thinking = False
        yielded_any = False
        terminal_yielded = False
        last_usage_metadata = None
        block_reason = None
        last_finish_reason = None
        assistant_prompt_message = AssistantPromptMessage(content="", tool_calls=[])
        # Messages actually emitted, for the no-metadata fallback estimate
        # (the per-part assistant_prompt_message only holds the last part).
        emitted_messages: list[AssistantPromptMessage] = []
        try:
            for chunk in response:
                chunk_usage_metadata = getattr(chunk, "usage_metadata", None)
                if chunk_usage_metadata is not None:
                    last_usage_metadata = chunk_usage_metadata
                prompt_feedback = getattr(chunk, "prompt_feedback", None)
                if prompt_feedback is not None and getattr(prompt_feedback, "block_reason", None):
                    block_reason = prompt_feedback.block_reason

                # GenAI SDK returns GenerateContentResponse objects
                if not hasattr(chunk, 'candidates') or not chunk.candidates:
                    continue

                candidate = chunk.candidates[0]

                candidate_finish = getattr(candidate, "finish_reason", None)
                if candidate_finish:
                    last_finish_reason = candidate_finish

                parts = candidate.content.parts if candidate.content else None
                if not parts:
                    if not candidate_finish:
                        continue
                    # A final, usage-only event can follow the last text segment.
                    parts = [types.Part()]

                # Check if this is the final chunk
                has_finish_reason = candidate_finish

                for part_index, part in enumerate(parts):
                    assistant_prompt_message = AssistantPromptMessage(content="", tool_calls=[])
                    skip_part = False

                    # Check for function call
                    if hasattr(part, 'function_call') and part.function_call:
                        # A thought part followed by a tool call must close the
                        # think block first, or the tag leaks into later turns.
                        if is_thinking:
                            assistant_prompt_message.content += "\n\n</think>"
                            is_thinking = False
                        # Extract thought_signature and encode it into the ToolCall.id
                        sig = _extract_thought_signature(part)
                        func_name = part.function_call.name
                        tool_call_id = _encode_tool_call_id(func_name, sig)

                        assistant_prompt_message.tool_calls.append(
                            AssistantPromptMessage.ToolCall(
                                id=tool_call_id,
                                type="function",
                                function=AssistantPromptMessage.ToolCall.ToolCallFunction(
                                    name=func_name,
                                    arguments=json.dumps(dict(part.function_call.args)) if hasattr(part.function_call,
                                                                                                   'args') else "{}",
                                ),
                            )
                        )
                    # Check for inline_data (image)
                    elif hasattr(part, 'inline_data') and part.inline_data:
                        inline_data = part.inline_data
                        mime_type = inline_data.mime_type
                        data = inline_data.data
                        if getattr(part, "thought", None) is True:
                            # Intermediate thought images are not final output
                            # images; never surface them as such.
                            skip_part = True
                        elif mime_type and data and mime_type.startswith("image/"):
                            mime_subtype = mime_type.split("/", maxsplit=1)[-1]
                            assistant_prompt_message = AssistantPromptMessage(
                                content=[
                                    ImagePromptMessageContent(
                                        format=mime_subtype,
                                        base64_data=base64.b64encode(data).decode(),
                                        mime_type=mime_type,
                                        detail=ImagePromptMessageContent.DETAIL.HIGH,
                                    )
                                ],
                                tool_calls=[],
                            )
                    # Check for text
                    elif hasattr(part, 'text') and part.text:
                        if part.thought is True and not is_thinking:
                            assistant_prompt_message.content += "<think>\n\n"
                            is_thinking = True
                        elif not part.thought and is_thinking:
                            # The wire emits thought=false for normal text
                            # parts (never null), so `is None` never closed.
                            assistant_prompt_message.content += "\n\n</think>"
                            is_thinking = False
                        assistant_prompt_message.content += part.text

                    if skip_part:
                        continue

                    index += 1

                    # Only the last part of a finish chunk is terminal;
                    # earlier parts stream normally (one finish signal total).
                    if not has_finish_reason or part_index < len(parts) - 1:
                        yielded_any = True
                        emitted_messages.append(assistant_prompt_message)
                        yield LLMResultChunk(
                            model=model,
                            prompt_messages=prompt_messages,
                            delta=LLMResultChunkDelta(index=index, message=assistant_prompt_message),
                        )
                    else:
                        yielded_any = True
                        terminal_yielded = True
                        # Force-close an open think block on the terminal chunk
                        # before pricing it (string content, or list content
                        # when the terminal part is an image after thought text).
                        if is_thinking:
                            if isinstance(assistant_prompt_message.content, str):
                                assistant_prompt_message.content += "\n\n</think>"
                            elif isinstance(assistant_prompt_message.content, list):
                                assistant_prompt_message.content.append(
                                    TextPromptMessageContent(data="\n\n</think>")
                                )
                            is_thinking = False
                        usage = self._gemini_usage(
                            model, credentials, chunk, prompt_messages, assistant_prompt_message
                        )

                        # For image responses (list content), skip grounding/reference processing
                        if isinstance(assistant_prompt_message.content, list):
                            emitted_messages.append(assistant_prompt_message)
                            yield LLMResultChunk(
                                model=model,
                                prompt_messages=prompt_messages,
                                delta=LLMResultChunkDelta(
                                    index=index,
                                    message=assistant_prompt_message,
                                    finish_reason=str(candidate.finish_reason) if candidate.finish_reason else None,
                                    usage=usage,
                                ),
                            )
                            continue

                        # Extract grounding metadata if present
                        reference_lines = []
                        grounding_chunks = []

                        try:
                            if hasattr(candidate, 'grounding_metadata') and candidate.grounding_metadata:
                                grounding_chunks = candidate.grounding_metadata.grounding_chunks or []
                        except (AttributeError, TypeError):
                            pass

                        if grounding_chunks:
                            for gc in grounding_chunks:
                                try:
                                    if hasattr(gc, 'web') and gc.web:
                                        title = getattr(gc.web, 'title', None)
                                        uri = getattr(gc.web, 'uri', None)
                                        if title and uri:
                                            reference_lines.append(f"<li><a href='{uri}'>{title}</a></li>")
                                except (AttributeError, TypeError):
                                    continue

                        if reference_lines:
                            reference_lines.insert(0, "<ol>")
                            reference_lines.append("</ol>")
                            reference_section = "\n\nGrounding Sources\n" + "\n".join(reference_lines)
                        else:
                            reference_section = ""

                        if is_first_gemini2_response and model.startswith("gemini-2.") and system_instruction:
                            integrated_text = f"{assistant_prompt_message.content}"
                            is_first_gemini2_response = False
                        else:
                            integrated_text = f"{assistant_prompt_message.content}{reference_section}"

                        assistant_message_with_refs = AssistantPromptMessage(
                            content=integrated_text,
                            tool_calls=assistant_prompt_message.tool_calls
                        )
                        emitted_messages.append(assistant_message_with_refs)

                        yield LLMResultChunk(
                            model=model,
                            prompt_messages=prompt_messages,
                            delta=LLMResultChunkDelta(
                                index=index,
                                message=assistant_message_with_refs,
                                finish_reason=str(candidate.finish_reason) if candidate.finish_reason else None,
                                usage=usage,
                            ),
                        )
        except InvokeError:
            raise
        except Exception as ex:
            # Map mid-stream API errors (rate limits, overload, ...) to their Dify error types.
            raise self._transform_invoke_error(ex) from ex

        if terminal_yielded:
            return
        if not yielded_any:
            # A prompt blocked upstream (SAFETY/blocklist) streams zero
            # content chunks; surface it instead of an empty stream.
            if block_reason is not None:
                raise InvokeBadRequestError(f"Gemini blocked the prompt: {block_reason}")
            raise InvokeBadRequestError("Gemini returned an empty response (no content received)")

        # The stream ended without a finish_reason chunk (abnormal
        # termination after content was delivered): emit a terminal chunk so
        # downstream consumers still receive usage and a finish signal.
        if last_usage_metadata is not None:
            prompt_tokens, completion_tokens = self._calculate_tokens_from_usage_metadata(last_usage_metadata)
        else:
            prompt_tokens = self.get_num_tokens(model, credentials, prompt_messages)
            completion_tokens = (
                self.get_num_tokens(
                    model, credentials, [self._flatten_emitted_stream_messages(emitted_messages)]
                )
                if emitted_messages
                else 0
            )
        usage = self._calc_response_usage(model, credentials, prompt_tokens, completion_tokens)
        usage = self._apply_gemini4_usage_adjustment(usage, model, credentials, last_usage_metadata)
        yield LLMResultChunk(
            model=model,
            prompt_messages=prompt_messages,
            delta=LLMResultChunkDelta(
                index=index + 1,
                message=AssistantPromptMessage(content="\n\n</think>" if is_thinking else ""),
                finish_reason=str(last_finish_reason) if last_finish_reason else None,
                usage=usage,
            ),
        )

    def _convert_one_message_to_text(self, message: PromptMessage) -> str:
        """
        Convert a single message to a string.

        :param message: PromptMessage to convert.
        :return: String representation of the message.
        """
        human_prompt = "\n\nuser:"
        ai_prompt = "\n\nmodel:"
        content = message.content
        if isinstance(content, list):
            content = "".join((c.data for c in content if c.type != PromptMessageContentType.IMAGE))
        if isinstance(message, UserPromptMessage):
            message_text = f"{human_prompt} {content}"
        elif isinstance(message, AssistantPromptMessage):
            message_text = f"{ai_prompt} {content}"
        elif isinstance(message, SystemPromptMessage | ToolPromptMessage):
            message_text = f"{human_prompt} {content}"
        else:
            raise ValueError(f"Got unknown type {message}")
        return message_text

    def _attachment_to_genai_part(self, content: Any) -> dict:
        """Convert an image/document/audio/video block to a GenAI inline-data part.

        Content may carry base64 data, a data: URL, or an http(s) URL; URL-only
        content is downloaded through the SSRF-guarded fetcher instead of being
        sent with ``data=None`` (the previous behavior for URL attachments).
        """
        mime_type = getattr(content, "mime_type", None)
        data: Optional[str] = content.base64_data
        raw_bytes: Optional[bytes] = None
        if not data and getattr(content, "url", None):
            url = content.url
            if url.startswith("data:"):
                header, _, data = url.partition(",")
                mime_type = mime_type or (header[len("data:"):].split(";")[0] or None)
            else:
                raw_bytes = _fetch_attachment(url, GEMINI_MAX_INLINE_BYTES)
                data = base64.b64encode(raw_bytes).decode("utf-8")
        if not data:
            raise InvokeBadRequestError(
                f"Attachment ({content.type}) carries neither data nor url"
            )
        if not mime_type and content.type == PromptMessageContentType.IMAGE and getattr(content, "format", None):
            mime_type = f"image/{content.format.lower()}"
        if not mime_type and raw_bytes and content.type == PromptMessageContentType.IMAGE:
            # Sniff the format from the fetched bytes (parity with the
            # Claude/Muse paths) instead of failing on a missing field.
            try:
                with Image.open(io.BytesIO(raw_bytes)) as img:
                    mime_type = f"image/{img.format.lower()}"
            except Exception as ex:
                raise InvokeBadRequestError(
                    f"Failed to read image from url {_redact_url(content.url)}, {ex}"
                ) from ex
        if not mime_type:
            raise InvokeBadRequestError(f"Missing mime_type for {content.type} attachment")
        return {"inline_data": {"mime_type": mime_type, "data": data}}

    def _format_message_to_genai_content(self, message: PromptMessage) -> dict:
        """
        Format a single message into content dict for GenAI SDK

        :param message: one PromptMessage
        :return: Content dict representation of message
        """
        if isinstance(message, UserPromptMessage):
            parts = []
            if isinstance(message.content, str):
                parts.append({"text": message.content})
            elif isinstance(message.content, list):
                for c in message.content:
                    if c.type == PromptMessageContentType.TEXT:
                        parts.append({"text": c.data})
                    elif c.type in [
                        PromptMessageContentType.IMAGE,
                        PromptMessageContentType.DOCUMENT,
                        PromptMessageContentType.AUDIO,
                        PromptMessageContentType.VIDEO
                    ]:
                        parts.append(self._attachment_to_genai_part(c))
                    else:
                        raise ValueError(f"Unsupported content type: {c.type}")
            return {"role": "user", "parts": parts}
        elif isinstance(message, AssistantPromptMessage):
            parts: list[dict] = []
            # Preserve the model's own text/image output ahead of function
            # calls (previously dropped whenever tool_calls were present).
            if isinstance(message.content, str):
                if message.content:
                    parts.append({"text": message.content})
            elif isinstance(message.content, list):
                for c in message.content:
                    if c.type == PromptMessageContentType.TEXT:
                        parts.append({"text": c.data})
                    elif c.type == PromptMessageContentType.IMAGE:
                        parts.append(self._attachment_to_genai_part(c))
                    else:
                        raise ValueError(f"Unsupported assistant content type: {c.type}")
            for tool_call in message.tool_calls or []:
                # Decode thought_signature from ToolCall.id if present
                # Falls back to bypass signature if not encoded
                _, signature = _decode_tool_call_id(tool_call.id)
                if not signature:
                    signature = DEFAULT_THOUGHT_SIGNATURE

                parts.append(
                    {
                        "function_call": {
                            "name": tool_call.function.name,
                            "args": _parse_claude_tool_input(tool_call.function.arguments),
                        },
                        "thought_signature": signature,
                    }
                )
            if not parts:
                parts = [{"text": ""}]
            return {"role": "model", "parts": parts}
        elif isinstance(message, ToolPromptMessage):
            tool_content = message.content
            if isinstance(tool_content, list):
                tool_content = "".join(
                    c.data for c in tool_content if c.type == PromptMessageContentType.TEXT
                )
            return {
                "role": "function",
                "parts": [
                    {
                        "function_response": {
                            "name": message.name,
                            "response": {"response": tool_content}
                        }
                    }
                ]
            }
        elif isinstance(message, SystemPromptMessage):
            return None
        else:
            raise ValueError(f"Got unknown type {message}")

    def _transform_invoke_error(self, error: Exception) -> InvokeError:
        if isinstance(error, anthropic.APIStatusError):
            # HTTP 413 can arrive as either APIStatusError or its ContentTooLargeError subclass.
            invoke_error = CLAUDE_STATUS_MAPPING.get(error.status_code)
            # Leave other SDK subclasses to the dedicated mappings below.
            if invoke_error is None and type(error) is anthropic.APIStatusError:
                invoke_error = CLAUDE_ERROR_TYPE_MAPPING.get(error.type or "")
            if invoke_error:
                return invoke_error(description=f"[vertex_ai] {invoke_error.description}, {error}")
        # google-genai raises its own errors.APIError hierarchy (not api_core
        # subclasses), so the mapping table alone misses every Gemini API error.
        if isinstance(error, genai_errors.APIError):
            mapped = map_api_status_error(error, "[vertex_ai]")
            if mapped is not None:
                return mapped
        transport_mapped = map_transport_error(error)
        if transport_mapped is not None:
            return transport_mapped
        # mistralai-gcp SDK errors carry a status_code but no shared base we
        # can map by type; restrict the generic branch to that SDK's errors so
        # anthropic subclasses (already handled above) are never hijacked.
        if type(error).__module__.startswith("mistralai"):
            mapped = map_api_status_error(error, "[vertex_ai]")
            if mapped is not None:
                return mapped
        return super()._transform_invoke_error(error)

    @property
    def _invoke_error_mapping(self) -> dict[type[InvokeError], list[type[Exception]]]:
        """
        Map model invoke error to unified error
        The key is the ermd = gml.GenerativeModel(model) error type thrown to the caller
        The value is the md = gml.GenerativeModel(model) error type thrown by the model,
        which needs to be converted into a unified error type for the caller.

        :return: Invoke emd = gml.GenerativeModel(model) error mapping
        """
        return {
            InvokeConnectionError: [exceptions.RetryError, anthropic.APIConnectionError],
            InvokeServerUnavailableError: [
                exceptions.ServiceUnavailable,
                exceptions.InternalServerError,
                exceptions.BadGateway,
                exceptions.GatewayTimeout,
                exceptions.DeadlineExceeded,
                anthropic.InternalServerError,
                anthropic.ServiceUnavailableError,
                anthropic.DeadlineExceededError,
            ],
            InvokeRateLimitError: [
                exceptions.ResourceExhausted,
                exceptions.TooManyRequests,
                anthropic.RateLimitError,
            ],
            InvokeAuthorizationError: [
                exceptions.Unauthenticated,
                exceptions.PermissionDenied,
                exceptions.Forbidden,
                anthropic.AuthenticationError,
            ],
            InvokeBadRequestError: [
                # Keep errors the plugin raises itself (e.g. unsupported documents) as bad requests.
                InvokeBadRequestError,
                anthropic.BadRequestError,
                # A 403 on Vertex usually means the model is not enabled for the project
                # (e.g. Marketplace terms not accepted). Authorization errors would replace
                # that message with a generic credentials hint, so keep it as a bad request.
                anthropic.PermissionDeniedError,
                anthropic.NotFoundError,
                anthropic.ConflictError,
                anthropic.UnprocessableEntityError,
                exceptions.BadRequest,
                exceptions.InvalidArgument,
                exceptions.FailedPrecondition,
                exceptions.OutOfRange,
                exceptions.NotFound,
                exceptions.MethodNotAllowed,
                exceptions.Conflict,
                exceptions.AlreadyExists,
                exceptions.Aborted,
                exceptions.LengthRequired,
                exceptions.PreconditionFailed,
                exceptions.RequestRangeNotSatisfiable,
                exceptions.Cancelled,
            ],
        }

    def _convert_schema_for_vertex(self, schema):
        """
        Convert JSON schema to Vertex AI's expected format (uppercase types)
        and validate structure. Automatically converts specific 'type' arrays:
        - ["string", "null"] -> type: "STRING", nullable: true
        - ["number", "string"] or ["string", "number"] -> type: "STRING"

        :param schema: The original JSON schema (dict, list, string, etc.)
        :return: Converted schema for Vertex AI or raises ValueError for invalid structures.
        :raises ValueError: If the schema contains unsupported structures or types.
        """
        if isinstance(schema, str):
            try:
                schema = json.loads(schema)
            except json.JSONDecodeError as e:
                raise ValueError(f"Input schema string is not valid JSON: {e}") from e

        if isinstance(schema, dict):
            converted_schema = {}
            # Define keys that expect nested schemas (dict)
            nested_schema_keys = {"properties", "items"}
            # Define keys that expect lists
            list_keys = {"enum", "required"}
            # Define keys that expect strings
            string_keys = {"description", "format"}  # Removed 'type' for special handling
            # Define keys that expect numbers
            number_keys = {"minimum", "maximum"}
            # Define keys that expect integers
            integer_keys = {"minItems", "maxItems"}
            # Define keys that expect booleans
            boolean_keys = {"nullable"}
            # Vertex AI specific key
            vertex_specific_keys = {"propertyOrdering"}  # Expects a list

            # All known keys *except* 'type' which has special handling below
            known_keys_minus_type = (
                nested_schema_keys | list_keys | string_keys | number_keys |
                integer_keys | boolean_keys | vertex_specific_keys
            )

            # --- Special Handling for 'type' key ---
            if "type" in schema:
                value = schema["type"]
                if isinstance(value, str):
                    # Standard case: single string type
                    converted_schema["type"] = value.upper()
                elif isinstance(value, list):
                    # Handle specific list patterns
                    # Use lowercased set for order-insensitive comparison
                    type_set = set(item.lower() if isinstance(item, str) else item for item in value)

                    if type_set == {"string", "null"}:
                        # Convert ["string", "null"] to type: STRING, nullable: true
                        converted_schema["type"] = "STRING"
                        converted_schema["nullable"] = True
                    elif type_set == {"number", "string"}:
                        # Convert ["number", "string"] to type: STRING
                        converted_schema["type"] = "STRING"
                    # Add more elif conditions here for other list types if needed in the future
                    # Example: elif type_set == {"integer", "null"}:
                    #             converted_schema["type"] = "INTEGER"
                    #             converted_schema["nullable"] = True
                    else:
                        # It's a list, but not one we know how to auto-convert
                        raise ValueError(
                            f"Invalid schema: Unsupported list value for 'type' key: {value}. "
                            f"Vertex AI expects a single string type. "
                            f"Auto-conversion only supported for ['string', 'null'] and ['number', 'string']."
                        )
                else:
                    # It's not a string and not a list - definitely invalid for 'type'
                    raise ValueError(
                        f"Invalid schema: Value for 'type' key must be a string or a supported list "
                        f"(like ['string', 'null']), but got {type(value).__name__}. Schema snippet: {{'type': {value}}}"
                    )
            # --- End Special Handling for 'type' key ---

            # --- Process other keys ---
            for key, value in schema.items():
                if key == "type":
                    continue  # Already handled above

                if key in nested_schema_keys:
                    if isinstance(value, dict):
                        if key == "properties":
                            converted_props = {}
                            for prop_name, prop_def in value.items():
                                # Recursively convert property definitions
                                converted_props[prop_name] = self._convert_schema_for_vertex(prop_def)
                            converted_schema[key] = converted_props
                        elif key == "items":
                            # Recursively convert item definition
                            converted_schema[key] = self._convert_schema_for_vertex(value)
                    else:
                        raise ValueError(
                            f"Invalid schema: Value for '{key}' key must be a dictionary, "
                            f"but got {type(value).__name__}. Schema snippet: {{'{key}': {value}}}"
                        )
                elif key in list_keys | vertex_specific_keys:
                    if isinstance(value, list):
                        if key == "required" and not all(isinstance(item, str) for item in value):
                            raise ValueError(f"Invalid schema: All items in 'required' list must be strings.")
                        # Copy list values directly for enum, required, propertyOrdering
                        converted_schema[key] = value
                    else:
                        raise ValueError(
                            f"Invalid schema: Value for '{key}' key must be a list, "
                            f"but got {type(value).__name__}. Schema snippet: {{'{key}': {value}}}"
                        )
                elif key in known_keys_minus_type:
                    # For other known keys, copy the value directly.
                    if key == "nullable" and not isinstance(value, bool):
                        # Allow nullable to be set by the type conversion logic above
                        if key not in converted_schema:  # Only raise if not already set by type logic
                            raise ValueError(f"Invalid schema: Value for 'nullable' must be boolean.")
                    elif key == "nullable" and key in converted_schema:
                        # If type logic set nullable=True, don't overwrite with potentially false value from original schema
                        pass
                    else:
                        converted_schema[key] = value
                else:
                    # Handle unknown keys: Ignore them as they are likely unsupported by Vertex AI
                    # print(f"Warning: Unknown schema key '{key}' encountered. Ignoring.")
                    pass  # Ignore unknown keys

            return converted_schema

        elif isinstance(schema, list):
            # Handle top-level lists (e.g., schema defining an array directly)
            return [self._convert_schema_for_vertex(item) for item in schema]

        else:
            # Handle primitive types (int, str, bool, None, float) - return as is
            if isinstance(schema, (int, str, bool, float)) or schema is None:
                return schema
            else:
                raise ValueError(f"Invalid schema component type: {type(schema).__name__}")

    def _get_system_instruction(self, *, prompt_messages: Sequence[PromptMessage]) -> str:
        # `prompt_messages` should be a sequence containing at least one
        # `SystemPromptMessage`.
        # If the sequence is empty or the first element is not a
        # `SystemPromptMessage`,
        # the method returns an empty string, effectively indicating the
        # absence of a system instruction.
        if len(prompt_messages) == 0:
            return ""
        if not isinstance(prompt_messages[0], SystemPromptMessage):
            return ""
        system_instruction = ""
        prompt = prompt_messages[0]
        if isinstance(prompt.content, str):
            system_instruction = prompt.content
        elif isinstance(prompt.content, list):
            system_instruction = ""
            for content in prompt.content:
                if isinstance(content, TextPromptMessageContent):
                    system_instruction += content.data
                else:
                    raise InvokeBadRequestError(
                        "system prompt content does not support image, document, video, audio"
                    )
        else:
            raise InvokeBadRequestError("system prompt content must be a string or a list of strings")
        return system_instruction
