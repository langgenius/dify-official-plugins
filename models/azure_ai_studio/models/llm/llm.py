import json
import logging
import re
from collections.abc import Generator, Sequence
from typing import Any, Optional, Union
from urllib import error as urllib_error
from urllib import parse as urllib_parse
from urllib import request as urllib_request

from azure.ai.inference import ChatCompletionsClient
from azure.ai.inference.models import (
    StreamingChatCompletionsUpdate,
)
from azure.core.credentials import AzureKeyCredential
from azure.core.exceptions import (
    ClientAuthenticationError,
    DecodeError,
    DeserializationError,
    HttpResponseError,
    ResourceExistsError,
    ResourceModifiedError,
    ResourceNotFoundError,
    ResourceNotModifiedError,
    SerializationError,
    ServiceRequestError,
    ServiceResponseError,
)
from dify_plugin.entities.model import (
    AIModelEntity,
    FetchFrom,
    I18nObject,
    ModelFeature,
    ModelPropertyKey,
    ModelType,
    ParameterRule,
    ParameterType,
)
from dify_plugin.entities.model.llm import (
    LLMMode,
    LLMResult,
    LLMResultChunk,
    LLMResultChunkDelta,
)
from dify_plugin.entities.model.message import (
    AssistantPromptMessage,
    PromptMessage,
    PromptMessageContentType,
    PromptMessageTool,
    SystemPromptMessage,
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

logger = logging.getLogger(__name__)

# Forward these parameters to the Azure AI Inference SDK only when they
# are explicitly present in model_parameters. This avoids 400 errors from
# Azure-hosted models that reject temperature and top_p together.
_PASSTHROUGH_PARAMETERS = (
    "temperature",
    "top_p",
    "top_k",
    "max_tokens",
    "max_completion_tokens",
    "presence_penalty",
    "frequency_penalty",
    "seed",
    "reasoning_effort",
    "user",
)

_ANTHROPIC_API_VERSION = "2023-06-01"
_ANTHROPIC_DEFAULT_MAX_TOKENS = 4096
_ANTHROPIC_PASSTHROUGH_PARAMETERS = ("temperature", "top_p", "top_k")
_ANTHROPIC_INVOKE_TIMEOUT_SECONDS = 300
_ANTHROPIC_VALIDATE_TIMEOUT_SECONDS = 30
_DATA_URI_RE = re.compile(r"^data:(?P<media_type>[^;]+);base64,(?P<data>.+)$", re.DOTALL)


class AzureAIStudioLargeLanguageModel(LargeLanguageModel):
    """
    Model class for Azure AI Studio large language model.
    """

    # Cache the client together with its signature so credential changes
    # do not accidentally reuse a client from another endpoint or API key.
    client: Any = None
    _client_signature: Optional[tuple] = None

    def _get_client(self, credentials: dict) -> ChatCompletionsClient:
        """
        Build or reuse the Azure AI Inference client.

        Recreate the client whenever endpoint, api_key, or api_version changes
        to prevent requests from leaking across credential sets.
        """
        endpoint = str(credentials.get("endpoint", ""))
        api_key = str(credentials.get("api_key", ""))
        api_version = credentials.get("api_version", "2024-05-01-preview")

        signature = (endpoint, api_key, api_version)
        if self.client is None or self._client_signature != signature:
            self.client = ChatCompletionsClient(
                endpoint=endpoint,
                credential=AzureKeyCredential(api_key),
                api_version=api_version,
            )
            self._client_signature = signature
        return self.client

    def _convert_prompt_message_to_dict(self, message: PromptMessage) -> dict:
        """
        Convert PromptMessage to dictionary format for Azure AI Studio API

        :param message: prompt message
        :return: message dict
        """
        if isinstance(message, UserPromptMessage):
            if isinstance(message.content, str):
                return {"role": "user", "content": message.content}
            elif isinstance(message.content, list):
                # Handle multimodal messages
                content = []
                for message_content in message.content:
                    if message_content.type == PromptMessageContentType.TEXT:
                        content.append({"type": "text", "text": message_content.data})
                    elif message_content.type == PromptMessageContentType.IMAGE:
                        # The content is a data URI (e.g., "data:image/png;base64,..."), which can be used directly.
                        content.append(
                            {
                                "type": "image_url",
                                "image_url": {"url": message_content.data},
                            }
                        )
                return {"role": "user", "content": content}
            else:
                return {"role": "user", "content": ""}
        elif isinstance(message, AssistantPromptMessage):
            message_dict = {"role": "assistant", "content": message.content or ""}
            if message.tool_calls:
                message_dict["tool_calls"] = [
                    {
                        "id": tool_call.id,
                        "type": tool_call.type or "function",
                        "function": {
                            "name": tool_call.function.name,
                            "arguments": tool_call.function.arguments,
                        },
                    }
                    for tool_call in message.tool_calls
                ]
            return message_dict
        elif isinstance(message, SystemPromptMessage):
            return {"role": "system", "content": message.content}
        elif isinstance(message, ToolPromptMessage):
            return {
                "role": "tool",
                "content": message.content,
                "tool_call_id": message.tool_call_id,
            }
        else:
            raise ValueError(f"Unknown message type {type(message)}")

    def _convert_tools(self, tools: Sequence[PromptMessageTool]) -> list[dict]:
        """
        Convert PromptMessageTool to Azure AI Studio tool format

        :param tools: tool messages
        :return: tool dicts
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

    def _convert_tool_calls(self, tool_calls) -> list[AssistantPromptMessage.ToolCall]:
        """
        Convert API tool calls to AssistantPromptMessage.ToolCall objects

        :param tool_calls: tool calls from API response
        :return: list of AssistantPromptMessage.ToolCall
        """
        result = []
        for tool_call in tool_calls:
            if hasattr(tool_call, "function"):
                result.append(
                    AssistantPromptMessage.ToolCall(
                        id=tool_call.id or "",
                        type="function",
                        function=AssistantPromptMessage.ToolCall.ToolCallFunction(
                            name=tool_call.function.name or "",
                            arguments=tool_call.function.arguments or "",
                        ),
                    )
                )
        return result

    def _collect_stop_words(
        self, model_parameters: dict, stop: Sequence[str] | None = None
    ) -> list[str]:
        """Merge user-configured and system-provided stop words."""
        user_stop = model_parameters.get("stop")
        stop_words: list[str] = []
        if isinstance(user_stop, list):
            stop_words.extend([s for s in user_stop if isinstance(s, str) and s])
        elif isinstance(user_stop, str) and user_stop:
            stop_words.append(user_stop)
        if stop:
            stop_words.extend([s for s in stop if isinstance(s, str) and s])
        return stop_words

    # =========================================================================
    # Microsoft Foundry Anthropic Support
    # =========================================================================

    def _is_anthropic_foundry_endpoint(self, endpoint: str | None) -> bool:
        """Check whether the endpoint targets a Microsoft Foundry Anthropic path."""
        if not endpoint or not isinstance(endpoint, str):
            return False
        parsed = urllib_parse.urlparse(endpoint.strip())
        segments = [seg.lower() for seg in parsed.path.split("/") if seg]
        if not segments:
            return False
        return (
            segments[-1:] == ["anthropic"]
            or segments[-2:] == ["anthropic", "v1"]
            or segments[-2:] == ["anthropic", "messages"]
            or segments[-3:] == ["anthropic", "v1", "messages"]
        )

    def _normalize_anthropic_endpoint(self, endpoint: str) -> str:
        """Strip trailing Messages API segments and query parameters."""
        parsed = urllib_parse.urlparse((endpoint or "").strip())
        path = parsed.path.rstrip("/")
        lower_path = path.lower()
        for suffix in ("/v1/messages", "/v1", "/messages"):
            if lower_path.endswith(suffix):
                path = path[: len(path) - len(suffix)]
                break
        return urllib_parse.urlunparse((parsed.scheme, parsed.netloc, path.rstrip("/"), "", "", ""))

    def _anthropic_messages_url(self, endpoint: str) -> str:
        """Build the native Anthropic Messages API URL."""
        return f"{self._normalize_anthropic_endpoint(endpoint)}/v1/messages"

    def _anthropic_headers(self, credentials: dict) -> dict[str, str]:
        """Build HTTP headers for Microsoft Foundry Anthropic requests."""
        return {
            "content-type": "application/json",
            "x-api-key": str(credentials.get("api_key", "")),
            "anthropic-version": _ANTHROPIC_API_VERSION,
        }

    def _parse_data_uri(self, value: str) -> tuple[str, str] | None:
        """Parse a base64 data URI into ``(media_type, base64_data)``."""
        match = _DATA_URI_RE.match(value or "")
        if not match:
            return None
        return match.group("media_type"), match.group("data")

    def _append_anthropic_message(
        self, messages: list[dict], role: str, content: str | list[dict]
    ) -> None:
        """Append a message while merging consecutive turns of the same role."""
        if not messages or messages[-1]["role"] != role:
            messages.append({"role": role, "content": content})
            return

        def _to_blocks(raw: str | list[dict]) -> list[dict]:
            if isinstance(raw, list):
                return list(raw)
            if isinstance(raw, str) and raw:
                return [{"type": "text", "text": raw}]
            return []

        merged = _to_blocks(messages[-1]["content"])
        merged.extend(_to_blocks(content))
        messages[-1]["content"] = merged if merged else ""

    def _convert_prompt_messages_to_anthropic(
        self, prompt_messages: Sequence[PromptMessage]
    ) -> tuple[str | None, list[dict]]:
        """Convert Dify prompt messages into Anthropic Messages API system and messages."""
        system_parts: list[str] = []
        messages: list[dict] = []

        for message in prompt_messages:
            if isinstance(message, SystemPromptMessage):
                if isinstance(message.content, str):
                    system_parts.append(message.content)
                elif isinstance(message.content, list):
                    for content in message.content:
                        if getattr(content, "type", None) == PromptMessageContentType.TEXT:
                            system_parts.append(content.data)
                continue

            if isinstance(message, UserPromptMessage):
                if isinstance(message.content, str):
                    self._append_anthropic_message(messages, "user", message.content)
                elif isinstance(message.content, list):
                    content_blocks: list[dict] = []
                    for content in message.content:
                        if content.type == PromptMessageContentType.TEXT:
                            content_blocks.append({"type": "text", "text": content.data})
                        elif content.type == PromptMessageContentType.IMAGE:
                            parsed = self._parse_data_uri(content.data)
                            if parsed:
                                media_type, base64_data = parsed
                                content_blocks.append(
                                    {
                                        "type": "image",
                                        "source": {
                                            "type": "base64",
                                            "media_type": media_type,
                                            "data": base64_data,
                                        },
                                    }
                                )
                            elif content.data:
                                content_blocks.append(
                                    {
                                        "type": "image",
                                        "source": {"type": "url", "url": content.data},
                                    }
                                )
                    self._append_anthropic_message(messages, "user", content_blocks or "")
                else:
                    self._append_anthropic_message(messages, "user", "")
                continue

            if isinstance(message, AssistantPromptMessage):
                content_blocks = []
                if message.content:
                    content_blocks.append({"type": "text", "text": message.content})
                for tool_call in message.tool_calls or []:
                    arguments = tool_call.function.arguments or "{}"
                    try:
                        tool_input = json.loads(arguments)
                        if not isinstance(tool_input, dict):
                            tool_input = {"raw": tool_input}
                    except (json.JSONDecodeError, TypeError):
                        tool_input = {"raw": arguments}
                    content_blocks.append(
                        {
                            "type": "tool_use",
                            "id": tool_call.id or "",
                            "name": tool_call.function.name or "",
                            "input": tool_input,
                        }
                    )
                self._append_anthropic_message(
                    messages, "assistant", content_blocks if content_blocks else ""
                )
                continue

            if isinstance(message, ToolPromptMessage):
                self._append_anthropic_message(
                    messages,
                    "user",
                    [
                        {
                            "type": "tool_result",
                            "tool_use_id": message.tool_call_id or "",
                            "content": message.content or "",
                        }
                    ],
                )
                continue

            raise ValueError(f"Unknown message type {type(message)}")

        system = "\n\n".join(part for part in system_parts if part).strip() or None
        return system, messages

    def _convert_tools_to_anthropic(self, tools: Sequence[PromptMessageTool]) -> list[dict]:
        """Convert Dify tools into Anthropic Messages API tool schemas."""
        return [
            {
                "name": tool.name,
                "description": tool.description or "",
                "input_schema": tool.parameters or {"type": "object", "properties": {}},
            }
            for tool in tools
        ]

    def _prepare_anthropic_payload(
        self,
        model: str,
        prompt_messages: Sequence[PromptMessage],
        model_parameters: dict,
        tools: Sequence[PromptMessageTool] | None = None,
        stop: Sequence[str] | None = None,
        stream: bool = True,
    ) -> dict[str, Any]:
        """Prepare request payload for the native Anthropic Messages API."""
        system, messages = self._convert_prompt_messages_to_anthropic(prompt_messages)

        max_tokens = model_parameters.get("max_tokens")
        if max_tokens is None:
            max_tokens = model_parameters.get("max_completion_tokens")
        if max_tokens is None:
            max_tokens = _ANTHROPIC_DEFAULT_MAX_TOKENS

        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "stream": stream,
            "max_tokens": max_tokens,
        }
        if system:
            payload["system"] = system

        for key in _ANTHROPIC_PASSTHROUGH_PARAMETERS:
            if key in model_parameters and model_parameters[key] is not None:
                payload[key] = model_parameters[key]

        stop_words = self._collect_stop_words(model_parameters, stop)
        if stop_words:
            payload["stop_sequences"] = stop_words

        if tools:
            payload["tools"] = self._convert_tools_to_anthropic(tools)

        return payload

    def _post_json(
        self,
        url: str,
        headers: dict[str, str],
        payload: dict,
        timeout: int = _ANTHROPIC_INVOKE_TIMEOUT_SECONDS,
    ):
        """Send an HTTP POST JSON request."""
        request = urllib_request.Request(
            url=url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST"
        )
        return urllib_request.urlopen(request, timeout=timeout)

    def _raise_anthropic_http_error(self, ex: urllib_error.HTTPError) -> None:
        """Map HTTP status codes from Foundry Anthropic endpoint to Dify errors."""
        try:
            body = ex.read().decode("utf-8", errors="replace")
        except (OSError, UnicodeDecodeError):
            body = str(ex)

        message = body or str(ex)
        if ex.code in {401, 403}:
            raise InvokeAuthorizationError(message) from ex
        if ex.code == 429:
            raise InvokeRateLimitError(message) from ex
        if ex.code >= 500:
            raise InvokeServerUnavailableError(message) from ex
        raise InvokeBadRequestError(message) from ex

    def _raise_anthropic_stream_error(self, error_payload: dict) -> None:
        """Map an Anthropic SSE error event payload to a Dify invoke error."""
        err_type = str(error_payload.get("type", ""))
        message = str(error_payload.get("message", "Anthropic streaming error"))
        if err_type in {"authentication_error", "permission_error"}:
            raise InvokeAuthorizationError(message)
        if err_type == "rate_limit_error":
            raise InvokeRateLimitError(message)
        if err_type in {"overloaded_error", "api_error"}:
            raise InvokeServerUnavailableError(message)
        raise InvokeBadRequestError(message)

    def _iter_sse_events(self, response) -> Generator[dict, None, None]:
        """Yield parsed SSE event dicts from a streaming HTTP response."""
        event_name: str | None = None
        data_lines: list[str] = []

        def _flush() -> dict | None:
            nonlocal event_name, data_lines
            if not data_lines:
                event_name = None
                return None
            raw_data = "\n".join(data_lines).strip()
            current_event = event_name
            event_name = None
            data_lines = []
            if not raw_data or raw_data == "[DONE]":
                return None
            return {"event": current_event, "data": json.loads(raw_data)}

        for raw_line in response:
            line = raw_line.decode("utf-8", errors="replace").rstrip("\r\n")
            if not line.strip():
                item = _flush()
                if item is not None:
                    yield item
                continue
            if line.startswith(":"):
                continue
            if line.startswith("event:"):
                event_name = line[len("event:") :].strip()
            elif line.startswith("data:"):
                data_lines.append(line[len("data:") :].strip())

        item = _flush()
        if item is not None:
            yield item

    def _handle_anthropic_stream_response(
        self, response, model: str, prompt_messages: Sequence[PromptMessage], credentials: dict
    ) -> Generator[LLMResultChunk, None, None]:
        """Yield LLMResultChunk objects from an Anthropic Messages SSE stream."""
        tool_buffers: dict[int, dict[str, Any]] = {}
        input_tokens = 0
        output_tokens = 0
        finish_reason: str | None = None
        final_emitted = False

        try:
            for item in self._iter_sse_events(response):
                data = item["data"]
                event_type = data.get("type") or item.get("event")

                if event_type == "error":
                    self._raise_anthropic_stream_error(data.get("error", {}))

                if event_type == "message_start":
                    msg_usage = data.get("message", {}).get("usage", {})
                    if "input_tokens" in msg_usage:
                        input_tokens = int(msg_usage["input_tokens"] or 0)
                    if "output_tokens" in msg_usage:
                        output_tokens = int(msg_usage["output_tokens"] or 0)
                    continue

                if event_type == "content_block_start":
                    block = data.get("content_block", {})
                    if block.get("type") == "tool_use":
                        tool_buffers[data.get("index", 0)] = {
                            "id": block.get("id", ""),
                            "name": block.get("name", ""),
                            "parts": [],
                        }
                    continue

                if event_type == "content_block_delta":
                    delta = data.get("delta", {})
                    delta_type = delta.get("type")
                    if delta_type == "text_delta" and delta.get("text"):
                        yield LLMResultChunk(
                            model=model,
                            prompt_messages=list(prompt_messages),
                            delta=LLMResultChunkDelta(
                                index=0,
                                message=AssistantPromptMessage(
                                    content=delta["text"],
                                    tool_calls=[],
                                ),
                            ),
                        )
                    elif delta_type == "input_json_delta":
                        state = tool_buffers.setdefault(
                            data.get("index", 0),
                            {"id": "", "name": "", "parts": []},
                        )
                        state["parts"].append(delta.get("partial_json", ""))
                    continue

                if event_type == "content_block_stop":
                    state = tool_buffers.pop(data.get("index", 0), None)
                    if not state:
                        continue
                    arguments = "".join(state["parts"]).strip() or "{}"
                    yield LLMResultChunk(
                        model=model,
                        prompt_messages=list(prompt_messages),
                        delta=LLMResultChunkDelta(
                            index=0,
                            message=AssistantPromptMessage(
                                content="",
                                tool_calls=[
                                    AssistantPromptMessage.ToolCall(
                                        id=state["id"],
                                        type="function",
                                        function=AssistantPromptMessage.ToolCall.ToolCallFunction(
                                            name=state["name"],
                                            arguments=arguments,
                                        ),
                                    )
                                ],
                            ),
                        ),
                    )
                    continue

                if event_type == "message_delta":
                    delta = data.get("delta", {})
                    if delta.get("stop_reason") is not None:
                        finish_reason = delta["stop_reason"]
                    delta_usage = data.get("usage", {})
                    if "input_tokens" in delta_usage:
                        input_tokens = int(delta_usage["input_tokens"] or 0)
                    if "output_tokens" in delta_usage:
                        output_tokens = int(delta_usage["output_tokens"] or 0)
                    continue

                if event_type == "message_stop":
                    usage = self._calc_response_usage(
                        model, credentials, input_tokens, output_tokens
                    )
                    final_emitted = True
                    yield LLMResultChunk(
                        model=model,
                        prompt_messages=list(prompt_messages),
                        delta=LLMResultChunkDelta(
                            index=0,
                            message=AssistantPromptMessage(content="", tool_calls=[]),
                            finish_reason=finish_reason,
                            usage=usage,
                        ),
                    )

            if not final_emitted and (finish_reason is not None or input_tokens or output_tokens):
                usage = self._calc_response_usage(model, credentials, input_tokens, output_tokens)
                yield LLMResultChunk(
                    model=model,
                    prompt_messages=list(prompt_messages),
                    delta=LLMResultChunkDelta(
                        index=0,
                        message=AssistantPromptMessage(content="", tool_calls=[]),
                        finish_reason=finish_reason,
                        usage=usage,
                    ),
                )
        except (urllib_error.URLError, TimeoutError, OSError) as ex:
            raise InvokeConnectionError(str(ex)) from ex
        finally:
            if hasattr(response, "close"):
                response.close()

    def _handle_anthropic_non_stream_response(
        self,
        response: dict,
        model: str,
        prompt_messages: Sequence[PromptMessage],
        credentials: dict,
    ) -> LLMResult:
        """Convert a non-streaming Anthropic Messages API response to LLMResult."""
        text_parts: list[str] = []
        tool_calls: list[AssistantPromptMessage.ToolCall] = []

        for block in response.get("content", []):
            if block.get("type") == "text":
                text_parts.append(block.get("text", ""))
            elif block.get("type") == "tool_use":
                tool_calls.append(
                    AssistantPromptMessage.ToolCall(
                        id=block.get("id", ""),
                        type="function",
                        function=AssistantPromptMessage.ToolCall.ToolCallFunction(
                            name=block.get("name", ""),
                            arguments=json.dumps(block.get("input", {})),
                        ),
                    )
                )

        usage = response.get("usage", {})
        assistant_prompt_message = AssistantPromptMessage(
            content="".join(text_parts),
            tool_calls=tool_calls,
        )
        return LLMResult(
            model=model,
            prompt_messages=list(prompt_messages),
            message=assistant_prompt_message,
            usage=self._calc_response_usage(
                model,
                credentials,
                int(usage.get("input_tokens", 0) or 0),
                int(usage.get("output_tokens", 0) or 0),
            ),
        )

    def _invoke_anthropic_foundry(
        self,
        model: str,
        credentials: dict,
        prompt_messages: Sequence[PromptMessage],
        model_parameters: dict,
        tools: Sequence[PromptMessageTool] | None = None,
        stop: Sequence[str] | None = None,
        stream: bool = True,
    ) -> LLMResult | Generator:
        """Invoke a Claude model hosted on Microsoft Foundry via the Messages API."""
        url = self._anthropic_messages_url(str(credentials.get("endpoint", "")))
        headers = self._anthropic_headers(credentials)
        payload = self._prepare_anthropic_payload(
            model=model,
            prompt_messages=prompt_messages,
            model_parameters=model_parameters,
            tools=tools,
            stop=stop,
            stream=stream,
        )

        try:
            response = self._post_json(url, headers, payload)
        except urllib_error.HTTPError as ex:
            self._raise_anthropic_http_error(ex)
        except (urllib_error.URLError, TimeoutError, OSError) as ex:
            raise InvokeConnectionError(str(ex)) from ex

        if stream:
            return self._handle_anthropic_stream_response(
                response=response,
                model=model,
                prompt_messages=prompt_messages,
                credentials=credentials,
            )

        try:
            body = json.loads(response.read().decode("utf-8", errors="replace"))
        except json.JSONDecodeError as ex:
            raise InvokeBadRequestError(f"Invalid Anthropic response JSON: {ex}") from ex
        finally:
            if hasattr(response, "close"):
                response.close()

        return self._handle_anthropic_non_stream_response(
            response=body,
            model=model,
            prompt_messages=prompt_messages,
            credentials=credentials,
        )

    def _invoke(
        self,
        model: str,
        credentials: dict,
        prompt_messages: Sequence[PromptMessage],
        model_parameters: dict,
        tools: Optional[Sequence[PromptMessageTool]] = None,
        stop: Optional[Sequence[str]] = None,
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
        endpoint = str(credentials.get("endpoint", ""))
        if self._is_anthropic_foundry_endpoint(endpoint):
            return self._invoke_anthropic_foundry(
                model=model,
                credentials=credentials,
                prompt_messages=prompt_messages,
                model_parameters=model_parameters,
                tools=tools,
                stop=stop,
                stream=stream,
            )

        client = self._get_client(credentials)

        messages = [
            self._convert_prompt_message_to_dict(msg) for msg in prompt_messages
        ]

        # Forward only parameters explicitly configured by the user. Some
        # Azure-hosted Claude, o-series, and reasoning models reject requests
        # that include both temperature and top_p.
        payload: dict[str, Any] = {
            "messages": messages,
            "stream": stream,
            "model": model,
        }
        for key in _PASSTHROUGH_PARAMETERS:
            if key in model_parameters and model_parameters[key] is not None:
                payload[key] = model_parameters[key]

        # Handle response_format as either a string option or a prebuilt dict.
        response_format = model_parameters.get("response_format")
        if response_format:
            if isinstance(response_format, dict):
                payload["response_format"] = response_format
            elif response_format == "json_schema":
                json_schema_raw = model_parameters.get("json_schema")
                if not json_schema_raw:
                    raise ValueError(
                        "json_schema must be provided when response_format is json_schema"
                    )
                if isinstance(json_schema_raw, str):
                    try:
                        json_schema_raw = json.loads(json_schema_raw)
                    except json.JSONDecodeError as exc:
                        raise ValueError(
                            f"Invalid json_schema format: {exc}"
                        ) from exc
                payload["response_format"] = {
                    "type": "json_schema",
                    "json_schema": json_schema_raw,
                }
            elif response_format != "text":
                payload["response_format"] = {"type": response_format}

        # Merge user-configured and system-provided stop words, up to four.
        stop_words = self._collect_stop_words(model_parameters, stop)
        if stop_words:
            payload["stop"] = stop_words[:4]

        if tools:
            payload["tools"] = self._convert_tools(tools)

        try:
            response = client.complete(**payload)
            if stream:
                return self._handle_stream_response(response, model, prompt_messages)
            return self._handle_non_stream_response(
                response, model, prompt_messages, credentials
            )
        except Exception as e:
            raise self._transform_invoke_error(e)

    def _handle_stream_response(
        self, response, model: str, prompt_messages: Sequence[PromptMessage]
    ) -> Generator:
        for chunk in response:
            if isinstance(chunk, StreamingChatCompletionsUpdate):
                if chunk.choices:
                    delta = chunk.choices[0].delta

                    # Handle content updates
                    if delta.content:
                        yield LLMResultChunk(
                            model=model,
                            prompt_messages=list(prompt_messages),
                            delta=LLMResultChunkDelta(
                                index=0,
                                message=AssistantPromptMessage(
                                    content=delta.content, tool_calls=[]
                                ),
                            ),
                        )

                    # Handle tool calls if present
                    if hasattr(delta, "tool_calls") and delta.tool_calls:
                        tool_calls = self._convert_tool_calls(delta.tool_calls)
                        if tool_calls:
                            yield LLMResultChunk(
                                model=model,
                                prompt_messages=list(prompt_messages),
                                delta=LLMResultChunkDelta(
                                    index=0,
                                    message=AssistantPromptMessage(
                                        content="", tool_calls=tool_calls
                                    ),
                                ),
                            )

    def _handle_non_stream_response(
        self,
        response,
        model: str,
        prompt_messages: Sequence[PromptMessage],
        credentials: dict,
    ) -> LLMResult:
        choice = response.choices[0]
        assistant_text = choice.message.content or ""

        # Handle tool calls if present
        tool_calls = []
        if hasattr(choice.message, "tool_calls") and choice.message.tool_calls:
            tool_calls = self._convert_tool_calls(choice.message.tool_calls)

        assistant_prompt_message = AssistantPromptMessage(
            content=assistant_text, tool_calls=tool_calls
        )

        usage = self._calc_response_usage(
            model,
            credentials,
            response.usage.prompt_tokens,
            response.usage.completion_tokens,
        )
        result = LLMResult(
            model=model,
            prompt_messages=list(prompt_messages),
            message=assistant_prompt_message,
            usage=usage,
        )
        if hasattr(response, "system_fingerprint"):
            result.system_fingerprint = response.system_fingerprint
        return result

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
        :return:
        """
        return 0

    def validate_credentials(self, model: str, credentials: dict) -> None:
        """
        Validate model credentials

        :param model: model name
        :param credentials: model credentials
        :return:
        """
        try:
            endpoint = str(credentials.get("endpoint", ""))
            api_key = str(credentials.get("api_key", ""))
            api_version = credentials.get("api_version", "2024-05-01-preview")
            if not endpoint or not api_key:
                raise CredentialsValidateFailedError(
                    "Both endpoint and api_key are required"
                )
            if self._is_anthropic_foundry_endpoint(endpoint):
                payload = self._prepare_anthropic_payload(
                    model=model,
                    prompt_messages=[
                        UserPromptMessage(content="I say 'ping', you say 'pong'. ping")
                    ],
                    model_parameters={"max_tokens": 16},
                    stream=False,
                )
                response = self._post_json(
                    self._anthropic_messages_url(endpoint),
                    self._anthropic_headers(credentials),
                    payload,
                    timeout=_ANTHROPIC_VALIDATE_TIMEOUT_SECONDS,
                )
                try:
                    json.loads(response.read().decode("utf-8", errors="replace"))
                finally:
                    if hasattr(response, "close"):
                        response.close()
                return
            client = ChatCompletionsClient(
                endpoint=endpoint,
                credential=AzureKeyCredential(api_key),
                api_version=api_version,
            )
            # Do not send sampling parameters during validation, since some
            # Claude and o-series models reject restricted combinations.
            client.complete(
                messages=[
                    {"role": "user", "content": "I say 'ping', you say 'pong'.ping"},
                ],
                model=model,
            )
        except CredentialsValidateFailedError:
            raise
        except urllib_error.HTTPError as ex:
            try:
                body = ex.read().decode("utf-8", errors="replace")
            except (OSError, UnicodeDecodeError):
                body = str(ex)
            raise CredentialsValidateFailedError(body or str(ex))
        except Exception as ex:
            raise CredentialsValidateFailedError(str(ex))

    @property
    def _invoke_error_mapping(self) -> dict[type[InvokeError], list[type[Exception]]]:
        """
        Map model invoke error to unified error
        The key is the error type thrown to the caller
        The value is the error type thrown by the model,
        which needs to be converted into a unified error type for the caller.

        :return: Invoke error mapping
        """
        return {
            InvokeConnectionError: [ServiceRequestError],
            InvokeServerUnavailableError: [ServiceResponseError],
            InvokeRateLimitError: [],
            InvokeAuthorizationError: [ClientAuthenticationError],
            InvokeBadRequestError: [
                HttpResponseError,
                DecodeError,
                ResourceExistsError,
                ResourceNotFoundError,
                ResourceModifiedError,
                ResourceNotModifiedError,
                SerializationError,
                DeserializationError,
                ValueError,
            ],
        }

    def get_customizable_model_schema(
        self, model: str, credentials: dict
    ) -> Optional[AIModelEntity]:
        """
        Used to define customizable model schema
        """
        # temperature and top_p are mutually exclusive or value-restricted on
        # some Azure-hosted Claude, mythos-preview, and o-series models. Keep
        # them optional so they are sent only when the user configures them.
        rules = [
            ParameterRule(
                name="temperature",
                type=ParameterType.FLOAT,
                use_template="temperature",
                required=False,
                label=I18nObject(zh_hans="温度", en_us="Temperature"),
                help=I18nObject(
                    zh_hans=(
                        "采样温度。部分模型（如 Claude opus-4-7、mythos-preview、"
                        "o-series 推理模型）不允许同时设置 temperature 和 top_p，"
                        "请只配置其中之一。"
                    ),
                    en_us=(
                        "Sampling temperature. Some models on Azure "
                        "(e.g. Claude opus-4-7, mythos-preview, o-series reasoning "
                        "models) do not allow temperature and top_p to be set at "
                        "the same time. Please configure only one of them."
                    ),
                ),
            ),
            ParameterRule(
                name="top_p",
                type=ParameterType.FLOAT,
                use_template="top_p",
                required=False,
                label=I18nObject(zh_hans="Top P", en_us="Top P"),
                help=I18nObject(
                    zh_hans=(
                        "核采样阈值。Claude opus-4-7 / mythos-preview 必须 ≥ 0.99，"
                        "且不要同时配置 temperature。"
                    ),
                    en_us=(
                        "Nucleus sampling threshold. For Claude opus-4-7 / "
                        "mythos-preview the value must be >= 0.99 and you should "
                        "not also set temperature."
                    ),
                ),
            ),
            ParameterRule(
                name="presence_penalty",
                type=ParameterType.FLOAT,
                use_template="presence_penalty",
                required=False,
                label=I18nObject(zh_hans="存在惩罚", en_us="Presence Penalty"),
            ),
            ParameterRule(
                name="frequency_penalty",
                type=ParameterType.FLOAT,
                use_template="frequency_penalty",
                required=False,
                label=I18nObject(zh_hans="频率惩罚", en_us="Frequency Penalty"),
            ),
            ParameterRule(
                name="max_tokens",
                type=ParameterType.INT,
                use_template="max_tokens",
                min=1,
                default=512,
                required=False,
                label=I18nObject(zh_hans="最大生成长度", en_us="Max Tokens"),
                help=I18nObject(
                    zh_hans=(
                        "生成内容的最大 token 数。OpenAI o-series / GPT-5 等推理"
                        "模型请改用 max_completion_tokens。"
                    ),
                    en_us=(
                        "Maximum number of tokens to generate. For OpenAI o-series "
                        "/ GPT-5 reasoning models please use max_completion_tokens "
                        "instead."
                    ),
                ),
            ),
            ParameterRule(
                name="max_completion_tokens",
                type=ParameterType.INT,
                required=False,
                min=1,
                label=I18nObject(
                    zh_hans="最大补全长度", en_us="Max Completion Tokens"
                ),
                help=I18nObject(
                    zh_hans=(
                        "用于 OpenAI o-series / GPT-5 等推理模型的输出长度限制。"
                        "若已设置 max_tokens 则忽略此项。"
                    ),
                    en_us=(
                        "Output length limit for OpenAI o-series / GPT-5 "
                        "reasoning models. Ignored when max_tokens is also set."
                    ),
                ),
            ),
            ParameterRule(
                name="seed",
                type=ParameterType.INT,
                required=False,
                label=I18nObject(zh_hans="随机种子", en_us="Seed"),
                help=I18nObject(
                    zh_hans="可复现采样的随机种子。",
                    en_us="Random seed used for reproducible sampling.",
                ),
            ),
            ParameterRule(
                name="response_format",
                type=ParameterType.STRING,
                required=False,
                options=["text", "json_object"],
                label=I18nObject(zh_hans="响应格式", en_us="Response Format"),
                help=I18nObject(
                    zh_hans=(
                        "强制模型按指定格式响应，json_object 要求模型输出合法 JSON。"
                    ),
                    en_us=(
                        "Force the model response to follow a specific format. "
                        "json_object requires the model to emit valid JSON."
                    ),
                ),
            ),
        ]

        # Expose reasoning_effort only when reasoning model support is enabled.
        if credentials.get("reasoning_support") == "true":
            rules.append(
                ParameterRule(
                    name="reasoning_effort",
                    type=ParameterType.STRING,
                    required=False,
                    options=["low", "medium", "high"],
                    label=I18nObject(zh_hans="推理强度", en_us="Reasoning Effort"),
                    help=I18nObject(
                        zh_hans="OpenAI o-series / GPT-5 推理模型的推理强度。",
                        en_us=(
                            "Reasoning effort level for OpenAI o-series / GPT-5 "
                            "reasoning models."
                        ),
                    ),
                )
            )

        features = []
        if credentials.get("vision_support") == "true":
            features.append(ModelFeature.VISION)
        if credentials.get("function_call_support") == "true":
            features.append(ModelFeature.TOOL_CALL)
            features.append(ModelFeature.MULTI_TOOL_CALL)
        if credentials.get("stream_tool_call_support") == "true":
            features.append(ModelFeature.STREAM_TOOL_CALL)

        entity = AIModelEntity(
            model=model,
            label=I18nObject(en_us=model),
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            model_type=ModelType.LLM,
            features=features,
            model_properties={
                ModelPropertyKey.CONTEXT_SIZE: int(
                    credentials.get("context_size", "4096")
                ),
                ModelPropertyKey.MODE: credentials.get("mode", LLMMode.CHAT),
            },
            parameter_rules=rules,
        )
        return entity
