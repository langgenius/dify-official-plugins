import base64
import copy
import hashlib
import io
import json
import logging
import math
import re
import threading
import time
from collections import OrderedDict
from collections.abc import Generator, Sequence
from types import SimpleNamespace
from typing import Any, Optional, Union, cast
from urllib.parse import urlparse

import tiktoken
from PIL import Image
from dify_plugin.entities.model import (
    AIModelEntity,
    FetchFrom,
    I18nObject,
    ModelFeature,
    ModelPropertyKey,
    ModelType,
    ParameterRule,
)
from dify_plugin.entities.model.llm import (
    LLMMode,
    LLMResult,
    LLMResultChunk,
    LLMResultChunkDelta,
)
from dify_plugin.entities.model.message import (
    AssistantPromptMessage,
    AudioPromptMessageContent,
    DocumentPromptMessageContent,
    ImagePromptMessageContent,
    PromptMessage,
    PromptMessageContentType,
    PromptMessageContentUnionTypes,
    PromptMessageFunction,
    PromptMessageTool,
    SystemPromptMessage,
    TextPromptMessageContent,
    ToolPromptMessage,
    UserPromptMessage,
)
from dify_plugin.errors.model import (
    CredentialsValidateFailedError,
    InvokeBadRequestError,
)
from dify_plugin.interfaces.model.large_language_model import LargeLanguageModel
from openai import Stream
from openai.types import Completion
from openai.types.chat import (
    ChatCompletion,
    ChatCompletionChunk,
    ChatCompletionMessageToolCall,
)
from openai.types.chat.chat_completion_chunk import ChoiceDeltaToolCall
from openai.types.responses import ResponseStreamEvent, Response

from ..common import _CommonAzureOpenAI
from ..constants import (
    LLM_BASE_MODELS,
    REASONING_EFFORT_NONE_UNSUPPORTED_MODELS,
    _get_max_tokens,
    _is_gpt_5plus,
    _is_gpt_6plus,
    _is_o_pro_series,
    uses_responses_api,
)
from ._metadata import apply_dify_metadata_if_enabled

_CUSTOM_BASE_MODEL = "Custom"
_DEFAULT_CUSTOM_CONTEXT_SIZE = 128000
_DEFAULT_CUSTOM_MAX_TOKENS = 16384

# Advisory model-catalogue cache (client.models.list()): bounded LRU, TTL,
# keyed by a digest of the full credential set (never plaintext keys).
_available_models_cache: "OrderedDict[str, tuple[float, list[str]]]" = OrderedDict()
_available_models_cache_lock = threading.Lock()
_AVAILABLE_MODELS_CACHE_MAX = 16
_AVAILABLE_MODELS_TTL_SECONDS = 300


def _available_models_cache_key(credentials: dict) -> str:
    parts = (
        str(credentials.get("openai_api_base") or ""),
        str(credentials.get("auth_method") or ""),
        str(credentials.get("openai_api_key") or ""),
        str(credentials.get("azure_client_id") or ""),
        str(credentials.get("azure_tenant_id") or ""),
        str(credentials.get("azure_client_secret") or ""),
        str(credentials.get("openai_api_version") or ""),
    )
    return hashlib.sha256("\x00".join(parts).encode()).hexdigest()


def _list_available_models(credentials: dict, client: Any) -> list[str]:
    """Advisory list of model ids exposed by the configured Azure resource.

    Purely informational (e.g. error suggestions): the inference ping remains
    the authoritative deployment validation. Fail-soft: any error returns []
    and is never treated as an authoritative "no models" answer. Cached per
    credential set (TTL, bounded LRU); failures are not cached as absence.
    """
    key = _available_models_cache_key(credentials)
    now = time.time()
    with _available_models_cache_lock:
        entry = _available_models_cache.get(key)
        if entry is not None and entry[0] > now:
            _available_models_cache.move_to_end(key)
            return entry[1]
    try:
        response = client.models.list(timeout=10)
        model_ids = [m.id for m in response.data]
    except Exception:
        # Transient failures are NOT cached as authoritative absence.
        return []
    with _available_models_cache_lock:
        _available_models_cache[key] = (now + _AVAILABLE_MODELS_TTL_SECONDS, model_ids)
        _available_models_cache.move_to_end(key)
        while len(_available_models_cache) > _AVAILABLE_MODELS_CACHE_MAX:
            _available_models_cache.popitem(last=False)
    return model_ids

logger = logging.getLogger(__name__)

THINKING_SERIES_COMPATIBILITY = ("o", "gpt-5", "gpt-6")


def _is_reasoning_family(base_model_name: str) -> bool:
    """Reasoning chat families that reject temperature/top_p/max_tokens/stop.

    Curated o* and gpt-5+ families; ``gpt-6-chat``/``gpt-6-codex`` variants
    are not reasoning in this sense (they use the standard chat route). The
    Responses-only ``oN-pro`` families (o1-pro, o3-pro) are also reasoning.
    Only OpenAI models are deployed via Azure OpenAI; other Foundry families
    (e.g. DeepSeek) belong to the azure_ai_studio plugin.
    """
    name = (base_model_name or "").lower()
    if _is_o_pro_series(name):
        return True
    if name.startswith(("o1", "o3", "o4")):
        return True
    if _is_gpt_5plus(name):
        return "chat" not in name and "codex" not in name
    return False


def _coerce_positive_int(value: Any, default: int) -> int:
    """Parse a positive-int credential; fall back to ``default`` when blank,
    non-numeric or non-positive."""
    try:
        parsed = int(str(value or "").strip())
    except (TypeError, ValueError):
        return default
    return parsed if parsed > 0 else default


class AzureOpenAILargeLanguageModel(_CommonAzureOpenAI, LargeLanguageModel):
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
        base_model_name = self._effective_base_model_name(credentials)
        ai_model_entity = self._resolve_model_entity(model, credentials)
        if self._uses_responses_api(base_model_name):
            return self._chat_generate_with_responses(
                model=model,
                credentials=credentials,
                prompt_messages=prompt_messages,
                model_parameters=model_parameters,
                tools=tools,
                stop=stop,
                stream=stream,
                user=user,
            )
        elif (
            ai_model_entity
            and ai_model_entity.entity.model_properties.get(ModelPropertyKey.MODE)
            == LLMMode.CHAT.value
        ):
            return self._chat_generate(
                model=model,
                credentials=credentials,
                prompt_messages=prompt_messages,
                model_parameters=model_parameters,
                tools=tools,
                stop=stop,
                stream=stream,
                user=user,
            )
        else:
            return self._generate(
                model=model,
                credentials=credentials,
                prompt_messages=prompt_messages,
                model_parameters=model_parameters,
                stop=stop,
                stream=stream,
                user=user,
            )

    def get_num_tokens(
        self,
        model: str,
        credentials: dict,
        prompt_messages: list[PromptMessage],
        tools: Optional[list[PromptMessageTool]] = None,
    ) -> int:
        model_entity = self._resolve_model_entity(model, credentials)
        model_mode = model_entity.entity.model_properties.get(ModelPropertyKey.MODE)
        if model_mode == LLMMode.CHAT.value:
            return self._num_tokens_from_messages(credentials, prompt_messages, tools)
        else:
            content = prompt_messages[0].content
            assert isinstance(content, str)
            return self._num_tokens_from_string(credentials, content)

    def validate_credentials(self, model: str, credentials: dict) -> None:
        if "openai_api_base" not in credentials:
            raise CredentialsValidateFailedError(
                "Azure OpenAI API Base Endpoint is required"
            )

        # Check authentication method
        auth_method = credentials.get("auth_method", "api_key")
        if auth_method == "api_key" and "openai_api_key" not in credentials:
            raise CredentialsValidateFailedError(
                "Azure OpenAI API key is required when using API Key authentication"
            )

        if not str(credentials.get("base_model_name") or "").strip():
            raise CredentialsValidateFailedError("Base Model Name is required")
        base_model_name = self._effective_base_model_name(credentials)
        if (
            str(credentials.get("base_model_name") or "")
            .strip()
            .lower()
            == _CUSTOM_BASE_MODEL.lower()
            and not str(credentials.get("custom_base_model_name") or "").strip()
        ):
            raise CredentialsValidateFailedError(
                "Custom Base Model is required when Base Model is set to Custom"
            )
        ai_model_entity = self._resolve_model_entity(model, credentials)
        if ai_model_entity is None:
            raise CredentialsValidateFailedError(
                f"Base Model Name {credentials['base_model_name']} is invalid"
            )

        client = None
        try:
            client = self._create_client(credentials, use_cache=False)
            if self._uses_responses_api(base_model_name):
                self._ensure_responses_api_supported(credentials, base_model_name)
                # Do not retain the credential-check ping. Azure defaults
                # store to true and keeps the response for 30 days.
                client.responses.create(
                    input="ping",
                    model=model,
                    max_output_tokens=16,
                    stream=False,
                    store=False,
                )
            elif _is_reasoning_family(base_model_name):
                # Reasoning models reject temperature/top_p and max_tokens;
                # omit them entirely.
                client.chat.completions.create(
                    messages=[{"role": "user", "content": "ping"}],
                    model=model,
                    max_completion_tokens=16,
                    stream=False,
                )
            elif (
                ai_model_entity.entity.model_properties.get(ModelPropertyKey.MODE)
                == LLMMode.CHAT.value
            ):
                client.chat.completions.create(
                    messages=[{"role": "user", "content": "ping"}],
                    model=model,
                    temperature=0,
                    max_tokens=16,
                    stream=False,
                )
            else:
                client.completions.create(
                    prompt="ping",
                    model=model,
                    temperature=0,
                    max_tokens=16,
                    stream=False,
                )
        except Exception as ex:
            # Advisory only: enrich the error with the model ids the resource
            # actually exposes (never authoritative; fail-soft).
            suggestions = []
            if client is not None:
                suggestions = _list_available_models(credentials, client)
            if suggestions:
                raise CredentialsValidateFailedError(
                    f"{ex}. Available models in this resource: "
                    f"{', '.join(suggestions[:10])}"
                )
            raise CredentialsValidateFailedError(str(ex))

    def get_customizable_model_schema(
        self, model: str, credentials: dict
    ) -> Optional[AIModelEntity]:
        ai_model_entity = self._resolve_model_entity(model, credentials)
        return ai_model_entity.entity if ai_model_entity else None

    def _generate(
        self,
        model: str,
        credentials: dict,
        prompt_messages: list[PromptMessage],
        model_parameters: dict,
        stop: Optional[list[str]] = None,
        stream: bool = True,
        user: Optional[str] = None,
    ) -> Union[LLMResult, Generator]:
        client = self._create_client(credentials)
        extra_model_kwargs = {}
        if stop:
            extra_model_kwargs["stop"] = stop
        if user:
            extra_model_kwargs["user"] = user

        # client.completions does not support reasoning_effort, verbosity or
        # reasoning_summary (Responses-API-only parameters)
        for key in ("reasoning_effort", "verbosity", "reasoning_summary"):
            if key in model_parameters:
                model_parameters.pop(key)
        response = client.completions.create(
            prompt=prompt_messages[0].content,
            model=model,
            stream=stream,
            **model_parameters,
            **extra_model_kwargs,
        )

        if stream:
            return self._handle_generate_stream_response(
                model, credentials, response, prompt_messages
            )
        return self._handle_generate_response(
            model, credentials, response, prompt_messages
        )

    def _handle_generate_response(
        self,
        model: str,
        credentials: dict,
        response: Completion,
        prompt_messages: list[PromptMessage],
    ):
        assistant_text = response.choices[0].text
        assistant_prompt_message = AssistantPromptMessage(content=assistant_text)
        if response.usage:
            prompt_tokens = response.usage.prompt_tokens
            completion_tokens = response.usage.completion_tokens
        else:
            content = prompt_messages[0].content
            assert isinstance(content, str)
            prompt_tokens = self._num_tokens_from_string(credentials, content)
            completion_tokens = self._num_tokens_from_string(
                credentials, assistant_text
            )
        usage = self._calc_response_usage(
            model, credentials, prompt_tokens, completion_tokens
        )
        result = LLMResult(
            model=response.model,
            prompt_messages=prompt_messages,
            message=assistant_prompt_message,
            usage=usage,
            system_fingerprint=response.system_fingerprint,
        )
        return result

    def _handle_generate_stream_response(
        self,
        model: str,
        credentials: dict,
        response: Stream[Completion],
        prompt_messages: list[PromptMessage],
    ) -> Generator:
        full_text = ""

        for chunk in response:
            if len(chunk.choices) == 0:
                continue
            delta = chunk.choices[0]
            if delta.finish_reason is None and (delta.text is None or delta.text == ""):
                continue

            text = delta.text or ""
            assistant_prompt_message = AssistantPromptMessage(content=text)
            full_text += text
            if delta.finish_reason is not None:
                if chunk.usage:
                    prompt_tokens = chunk.usage.prompt_tokens
                    completion_tokens = chunk.usage.completion_tokens
                else:
                    content = prompt_messages[0].content
                    assert isinstance(content, str)
                    prompt_tokens = self._num_tokens_from_string(credentials, content)
                    completion_tokens = self._num_tokens_from_string(
                        credentials, full_text
                    )
                usage = self._calc_response_usage(
                    model, credentials, prompt_tokens, completion_tokens
                )

                yield LLMResultChunk(
                    model=chunk.model,
                    prompt_messages=prompt_messages,
                    system_fingerprint=chunk.system_fingerprint,
                    delta=LLMResultChunkDelta(
                        index=delta.index,
                        message=assistant_prompt_message,
                        finish_reason=delta.finish_reason,
                        usage=usage,
                    ),
                )
            else:
                yield LLMResultChunk(
                    model=chunk.model,
                    prompt_messages=prompt_messages,
                    system_fingerprint=chunk.system_fingerprint,
                    delta=LLMResultChunkDelta(
                        index=delta.index, message=assistant_prompt_message
                    ),
                )

    def _chat_generate(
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
        base_model_name = self._effective_base_model_name(credentials)
        client = self._create_client(credentials)
        response_format = model_parameters.get("response_format")
        json_schema = model_parameters.pop("json_schema", None)
        if response_format:
            if response_format == "json_schema":
                if not json_schema:
                    raise ValueError(
                        "Must define JSON Schema when the response format is json_schema"
                    )
                try:
                    schema = json.loads(json_schema)
                except Exception:
                    raise ValueError(f"not correct json_schema format: {json_schema}")
                model_parameters["response_format"] = {
                    "type": "json_schema",
                    "json_schema": schema,
                }
            else:
                model_parameters["response_format"] = {"type": response_format}
        extra_model_kwargs = {}
        if tools:
            extra_model_kwargs["tools"] = [
                PromptMessageFunction(function=tool).model_dump(mode="json")
                for tool in tools
            ]
        if stop:
            extra_model_kwargs["stop"] = stop
        if user:
            extra_model_kwargs["safety_identifier"] = user
        if stream and self._supports_stream_options(credentials):
            # stream_options predates some dated Azure API versions; when the
            # endpoint cannot accept it, usage falls back to tiktoken
            # estimation inside the streaming handler (has_usage flag).
            extra_model_kwargs["stream_options"] = {"include_usage": True}
        prompt_messages = self._clear_illegal_prompt_messages(
            base_model_name, prompt_messages
        )
        block_as_stream = False
        if _is_reasoning_family(base_model_name):
            # Reasoning chat families reject temperature/top_p/max_tokens;
            # translate max_tokens for custom families (curated o* parameter
            # rules already name max_completion_tokens).
            if "max_tokens" in model_parameters:
                model_parameters["max_completion_tokens"] = model_parameters.pop(
                    "max_tokens"
                )
            for key in ("temperature", "top_p"):
                if key in model_parameters:
                    del model_parameters[key]
            if "stop" in extra_model_kwargs:
                del extra_model_kwargs["stop"]
            if base_model_name.lower().startswith("o1"):
                # o1 and o1-* do not support streaming
                # https://learn.microsoft.com/en-us/azure/ai-services/openai/how-to/reasoning#api--feature-support
                if stream:
                    block_as_stream = True
                    stream = False
                    if "stream_options" in extra_model_kwargs:
                        del extra_model_kwargs["stream_options"]
        # o1-mini does not support reasoning_effort at all.
        if base_model_name.lower().startswith("o1-mini"):
            if "reasoning_effort" in model_parameters:
                del model_parameters["reasoning_effort"]
        # reasoning_summary is Responses-API-only: the chat completions route
        # rejects it. reasoning_effort/verbosity ARE accepted on the versionless
        # chat route (verified live), so they are forwarded as-is.
        if "reasoning_summary" in model_parameters:
            del model_parameters["reasoning_summary"]

        messages: Any = [
            self._convert_prompt_message_to_dict(m) for m in prompt_messages
        ]

        # Optional: attach Dify app_id as Azure OpenAI request metadata. Default
        # disabled; opt-in via the enable_request_metadata credential. When
        # enabled, store=true is set alongside the metadata (the API only
        # accepts metadata when store is enabled), persisting the request to
        # Stored Completions on the Azure OpenAI resource.
        apply_dify_metadata_if_enabled(extra_model_kwargs, credentials)

        response = client.chat.completions.create(
            messages=messages,
            model=model,
            stream=stream,
            **model_parameters,
            **extra_model_kwargs,
        )

        if stream:
            return self._handle_chat_generate_stream_response(
                model, credentials, response, prompt_messages, tools
            )
        block_result = self._handle_chat_generate_response(
            model, credentials, response, prompt_messages, tools
        )
        if block_as_stream:
            return self._handle_chat_block_as_stream_response(
                block_result, prompt_messages, stop
            )

        return block_result

    def _chat_generate_with_responses(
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
        Generate chat responses with the OpenAI Responses API.

        Reference: https://platform.openai.com/docs/guides/migrate-to-responses
        """
        base_model_name = self._effective_base_model_name(credentials)
        self._ensure_responses_api_supported(credentials, base_model_name)
        client = self._create_client(credentials)

        # Preserve the existing GPT-5 restriction on temperature and top_p.
        # For GPT-6+, forward sampling parameters only with explicit reasoning_effort=none.
        # Chat and Codex variants retain their existing handling.
        # Responses-only ``oN-pro`` families (o1-pro/o3-pro) are reasoning models
        # that reject temperature/top_p (sampling is never forwarded).
        is_reasoning_model = self._uses_responses_api(base_model_name) and (
            (_is_gpt_5plus(base_model_name) or _is_o_pro_series(base_model_name))
            and "chat" not in base_model_name.lower()
            and "codex" not in base_model_name.lower()
        )
        # GPT-6.2 (and the other Azure reasoning families in this set) reject
        # ``reasoning_effort`` "none". The listed models are exactly the ones
        # that reject it; gpt-6-sol/gpt-6-luna/gpt-6.1-terra accept it, so this
        # must stay an explicit allowlist and never a generic "gpt-6+" check.
        # Fail fast here (the schema already hides "none", but Custom/older
        # configs can still forward it) instead of waiting for a provider 400.
        if (
            model_parameters.get("reasoning_effort") == "none"
            and base_model_name in REASONING_EFFORT_NONE_UNSUPPORTED_MODELS
        ):
            raise InvokeBadRequestError(
                f"{base_model_name} does not support reasoning effort none"
            )
        supports_sampling = not is_reasoning_model or (
            _is_gpt_6plus(base_model_name)
            and model_parameters.get("reasoning_effort") == "none"
        )

        # Convert prompt messages to the Responses API format
        input_messages = self._convert_prompt_messages_to_responses_input(prompt_messages)

        # Build parameters for the Responses API.
        # Azure defaults store to true and retains each response for 30 days.
        # Set false before apply_dify_metadata_if_enabled: if store is already
        # false, that helper returns and does not set store=true or metadata.
        responses_params = {
            "model": model,
            "input": input_messages,
        }
        responses_params["store"] = False

        # Map model parameters to the Responses API.
        if supports_sampling:
            if model_parameters.get("temperature") is not None:
                responses_params["temperature"] = model_parameters["temperature"]
            if model_parameters.get("top_p") is not None:
                responses_params["top_p"] = model_parameters["top_p"]
        if "max_tokens" in model_parameters:
            responses_params["max_output_tokens"] = model_parameters["max_tokens"]
        elif "max_completion_tokens" in model_parameters:
            responses_params["max_output_tokens"] = model_parameters["max_completion_tokens"]

        web_search_tool, include_web_search_sources = self._extract_web_search_configuration(
            model_parameters
        )
        response_tools = []

        # Handle function tools in the Responses API format.
        if tools:
            for tool in tools:
                # Ensure parameters are valid JSON objects
                parameters = tool.parameters
                if isinstance(parameters, str):
                    try:
                        parameters = json.loads(parameters)
                    except json.JSONDecodeError:
                        parameters = {"type": "object", "properties": {}}
                elif not isinstance(parameters, dict):
                    parameters = {"type": "object", "properties": {}}

                tool_dict = {
                    "type": "function",
                    "name": tool.name,
                    "description": tool.description or "",
                    "parameters": parameters
                }
                response_tools.append(tool_dict)

        if web_search_tool:
            response_tools.append(web_search_tool)

        if response_tools:
            responses_params["tools"] = response_tools
            responses_params["tool_choice"] = "auto"

        if include_web_search_sources and web_search_tool:
            include_fields = responses_params.get("include")
            if not isinstance(include_fields, list):
                include_fields = []
            include_item = "web_search_call.action.sources"
            if include_item not in include_fields:
                include_fields.append(include_item)
            responses_params["include"] = include_fields

        # Handle the user identifier
        if user:
            responses_params["safety_identifier"] = user

        # Stop sequences are not supported by the Responses API at all
        # (the SDK's responses.create has no such parameter). They are
        # enforced client-side inside the response handlers below.

        # Handle the response format
        response_format = model_parameters.get("response_format")
        if response_format:
            if response_format == "json_schema":
                json_schema_data = model_parameters.get("json_schema", {})
                # Ensure json_schema is an object rather than a string
                if isinstance(json_schema_data, str):
                    try:
                        json_schema_data = json.loads(json_schema_data)
                    except json.JSONDecodeError:
                        json_schema_data = {}

                raw_schema = json_schema_data.get("schema", {})
                adapted_schema = self._adapt_schema_for_structured_outputs(raw_schema)
                responses_params["text"] = {
                    "format": {
                        "type": "json_schema",
                        "name": json_schema_data.get("name", "response"),
                        "schema": adapted_schema
                    }
                }
            else:
                responses_params["text"] = {
                    "format": {"type": response_format}
                }

        # Handle verbosity
        if "verbosity" in model_parameters:
            if "text" not in responses_params:
                responses_params["text"] = {}
            responses_params["text"]["verbosity"] = model_parameters["verbosity"]

        # Handle reasoning parameters
        reasoning = {}
        if "reasoning_effort" in model_parameters:
            reasoning["effort"] = model_parameters["reasoning_effort"]
        # reasoning_summary is unsupported on the Responses-only oN-pro
        # families (per the Azure reasoning feature matrix); forwarding it
        # would 400. The synthetic/curated entity still exposes the rule for
        # family-appropriate models, so it is dropped here only when unsupported.
        if "reasoning_summary" in model_parameters and not _is_o_pro_series(
            base_model_name
        ):
            reasoning["summary"] = model_parameters["reasoning_summary"]
        if reasoning:
            responses_params["reasoning"] = reasoning

        # Optional: attach Dify app_id as Azure OpenAI request metadata. Default
        # disabled; opt-in via the enable_request_metadata credential. Metadata
        # requires store=true (see _metadata.py). store is already false above,
        # so the helper returns and leaves this request unstored. Keep Enable
        # request metadata Disabled on the credential.
        apply_dify_metadata_if_enabled(responses_params, credentials)

        # Log only non-sensitive routing information: the full payload can
        # contain user input, tool schemas, document URLs and base64 data.
        logger.info(
            f"llm request with responses api: model={model}, stream={stream}, "
            f"param_keys={sorted(responses_params.keys())}"
        )

        # Call the Responses API. The Responses-only oN-pro families (o1-pro,
        # o3-pro) do not support streaming (Azure reasoning feature matrix), so
        # a streaming request is downgraded to a blocking call and the single
        # LLMResult is wrapped into a one-chunk generator to preserve the Dify
        # streaming contract.
        if stream and _is_o_pro_series(base_model_name):
            block_as_stream = True
            stream = False
        else:
            block_as_stream = False

        response = client.responses.create(
            **responses_params,
            stream=stream,
        )

        if block_as_stream:
            block_result = self._handle_responses_response(
                model, credentials, response, prompt_messages, tools, stop=stop
            )
            return self._handle_responses_block_as_stream(
                block_result, prompt_messages, stop=stop
            )
        elif stream:
            return self._handle_responses_stream_response(
                model, credentials, response, prompt_messages, tools, stop=stop
            )
        else:
            return self._handle_responses_response(
                model, credentials, response, prompt_messages, tools, stop=stop
            )

    @staticmethod
    def _extract_web_search_configuration(
        model_parameters: dict,
    ) -> tuple[Optional[dict[str, Any]], bool]:
        enable_web_search = model_parameters.pop("enable_web_search", False)
        include_sources = model_parameters.pop("web_search_include_sources", False)
        country = model_parameters.pop("web_search_user_country", None)
        allowed_domains = model_parameters.pop("web_search_allowed_domains", None)

        if not enable_web_search:
            return None, False

        web_search_tool: dict[str, Any] = {"type": "web_search"}

        if country is not None:
            normalized_country = str(country).strip().upper()
            if normalized_country:
                if not re.fullmatch(r"[A-Z]{2}", normalized_country):
                    raise ValueError(
                        "web_search_user_country must be a 2-letter ISO country code."
                    )
                web_search_tool["user_location"] = {
                    "type": "approximate",
                    "country": normalized_country,
                }

        normalized_domains = AzureOpenAILargeLanguageModel._normalize_allowed_domains(
            allowed_domains
        )
        if normalized_domains:
            web_search_tool["filters"] = {"allowed_domains": normalized_domains}

        return web_search_tool, include_sources

    @staticmethod
    def _normalize_allowed_domains(raw_domains: Any) -> list[str]:
        if raw_domains is None:
            return []

        if isinstance(raw_domains, str):
            candidates = re.split(r"[\s,\n\r]+", raw_domains)
        elif isinstance(raw_domains, Sequence):
            candidates = [str(item) for item in raw_domains]
        else:
            candidates = [str(raw_domains)]

        normalized_domains: list[str] = []
        seen_domains: set[str] = set()

        for candidate in candidates:
            token = candidate.strip()
            if not token:
                continue

            parsed = urlparse(token if "://" in token else f"https://{token}")
            host = parsed.netloc
            host = host.strip().lower().rstrip(".")
            if ":" in host:
                host = host.split(":", 1)[0]

            if not host:
                continue
            if not re.fullmatch(r"[a-z0-9.-]+", host):
                raise ValueError(f"Invalid domain in web_search_allowed_domains: {token}")

            if host not in seen_domains:
                seen_domains.add(host)
                normalized_domains.append(host)

        if len(normalized_domains) > 100:
            raise ValueError("web_search_allowed_domains can contain at most 100 domains.")

        return normalized_domains

    def _convert_prompt_messages_to_responses_input(
        self, prompt_messages: list[PromptMessage]
    ) -> list[dict]:
        """Convert prompt messages to the Responses API input format."""
        input_messages = []

        for message in prompt_messages:
            if isinstance(message, SystemPromptMessage):
                if isinstance(message.content, str):
                    input_messages.append({
                        "role": "developer",
                        "content": message.content
                    })
                else:
                    content_parts = AzureOpenAILargeLanguageModel._convert_multimodal_content_to_responses_parts(
                        message.content
                    )
                    if content_parts:
                        input_messages.append({
                            "role": "developer",
                            "content": content_parts
                        })
            elif isinstance(message, UserPromptMessage):
                if isinstance(message.content, str):
                    input_messages.append({
                        "role": "user",
                        "content": message.content
                    })
                else:
                    # Handle multimodal content
                    content_parts = AzureOpenAILargeLanguageModel._convert_multimodal_content_to_responses_parts(
                        message.content
                    )
                    if content_parts:
                        input_messages.append({
                            "role": "user",
                            "content": content_parts
                        })
                    else:
                        # All content items were unsupported types (e.g. VIDEO).
                        # Do NOT append {"role": "user", "content": []} —
                        # the Azure Responses API rejects empty content arrays
                        # with "Unsupported data type".
                        logger.debug(
                            "Skipping UserPromptMessage: no content items could be "
                            "converted to a Responses API format."
                        )
            elif isinstance(message, AssistantPromptMessage):
                # Multi-round agent history often pairs prose with tool
                # calls; both halves must reach the Responses input.
                if message.content:
                    input_messages.append({
                        "role": "assistant",
                        "content": message.content,
                    })
                for tc in message.tool_calls or []:
                    input_messages.append({
                        "type": "function_call",
                        "call_id": tc.id,
                        "name": tc.function.name,
                        "arguments": tc.function.arguments,
                    })
            elif isinstance(message, ToolPromptMessage):
                # Responses API requires tool results as function_call_output items.
                # The call_id links back to the function_call item
                # that triggered this tool call.
                input_messages.append({
                    "type": "function_call_output",
                    "call_id": message.tool_call_id,
                    "output": message.content,
                })

        return input_messages

    @staticmethod
    def _convert_multimodal_content_to_responses_parts(
        content_items: Optional[list[PromptMessageContentUnionTypes]],
    ) -> list[dict[str, Any]]:
        content_parts: list[dict[str, Any]] = []
        for content_item in content_items or []:
            if content_item.type == PromptMessageContentType.TEXT:
                text_content = cast(TextPromptMessageContent, content_item)
                content_parts.append({
                    "type": "input_text",
                    "text": text_content.data
                })
            elif content_item.type == PromptMessageContentType.IMAGE:
                image_content = cast(ImagePromptMessageContent, content_item)
                image_part = {
                    "type": "input_image",
                }
                if image_content.url:
                    image_part["image_url"] = image_content.url
                else:
                    image_part["image_url"] = image_content.data
                if image_content.detail:
                    image_part["detail"] = image_content.detail.value
                content_parts.append(image_part)
            elif content_item.type == PromptMessageContentType.DOCUMENT:
                doc_content = cast(DocumentPromptMessageContent, content_item)
                file_part: dict[str, Any] = {"type": "input_file"}
                if doc_content.url:
                    file_part["file_url"] = doc_content.url
                elif doc_content.base64_data:
                    file_part["filename"] = doc_content.filename or "document"
                    file_part["file_data"] = (
                        f"data:{doc_content.mime_type};base64,{doc_content.base64_data}"
                    )
                if len(file_part) > 1:
                    content_parts.append(file_part)
        return content_parts

    def _handle_responses_response(
        self,
        model: str,
        credentials: dict,
        response: Response,
        prompt_messages: list[PromptMessage],
        tools: Optional[list[PromptMessageTool]] = None,
        stop: Optional[list[str]] = None,
    ) -> LLMResult:
        """Handle non-streaming Responses API responses."""
        # Keep synthetic reasoning separate from output text so that
        # client-side stop enforcement never cuts inside the reasoning
        # wrapper.
        reasoning_text = ""
        message_text = ""

        # Inspect the actual response structure
        if hasattr(response, 'output') and response.output:
            # Standard Responses API format
            for item in response.output:
                item_type = getattr(item, 'type', '')
                if item_type == "reasoning":
                    # Reasoning summary: wrap with <think> tags
                    summary_list = getattr(item, 'summary', [])
                    summary_text = "\n".join(
                        s.text for s in summary_list if hasattr(s, 'text') and s.text
                    )
                    if summary_text:
                        reasoning_text += summary_text
                elif item_type == "message":
                    # message.content can be a string or a list of segments
                    item_content = getattr(item, 'content', None)
                    if isinstance(item_content, str):
                        if item_content:
                            message_text += item_content
                    elif isinstance(item_content, list):
                        for part in item_content:
                            part_type = getattr(part, 'type', '')
                            if part_type in ("output_text", "text", "input_text"):
                                text_val = getattr(part, 'text', '')
                                if text_val:
                                    message_text += text_val
                elif item_type in ("output_text", "text"):
                    # Some implementations return output_text/text entries directly
                    text_val = getattr(item, 'text', '')
                    if text_val:
                        message_text += text_val
        elif hasattr(response, 'text') and response.text:
            # Fallback format
            message_text = response.text
        elif hasattr(response, 'content') and response.content:
            # Direct content format
            message_text = response.content

        # Client-side stop enforcement applies only to output text.
        stop_sequences = [s for s in (stop or []) if s]
        if stop_sequences:
            cut = self._earliest_stop_cut(message_text, stop_sequences)
            if cut != -1:
                message_text = message_text[:cut]
        if reasoning_text:
            content = (
                "<think>\n" + reasoning_text + "\n</think>"
            )
        else:
            content = ""
        content += message_text

        # Handle tool calls
        tool_calls = []
        if hasattr(response, 'output') and response.output:
            for item in response.output:
                item_type = getattr(item, 'type', '')
                if item_type == "function_call":
                    # Handle the Responses API tool call format
                    function_name = getattr(item, 'name', '')
                    function_args = getattr(item, 'arguments', '')
                    call_id = getattr(item, 'call_id', '') or getattr(item, 'id', '')

                    # Ensure the arguments are valid JSON strings
                    if isinstance(function_args, dict):
                        args_str = json.dumps(function_args)
                    elif isinstance(function_args, str):
                        args_str = function_args
                    else:
                        args_str = "{}"

                    tool_call = AssistantPromptMessage.ToolCall(
                        id=call_id,
                        type="function",
                        function=AssistantPromptMessage.ToolCall.ToolCallFunction(
                            name=function_name,
                            arguments=args_str
                        )
                    )
                    tool_calls.append(tool_call)

        assistant_prompt_message = AssistantPromptMessage(
            content=content,
            tool_calls=tool_calls
        )

        # Calculate token usage
        prompt_tokens = 0
        completion_tokens = 0

        if hasattr(response, 'usage') and response.usage:
            usage_obj = response.usage
            # Support Responses API usage fields
            prompt_tokens = getattr(usage_obj, 'input_tokens', None) or getattr(usage_obj, 'prompt_tokens', 0)
            completion_tokens = getattr(usage_obj, 'output_tokens', None) or getattr(usage_obj, 'completion_tokens', 0)
        else:
            # Estimate usage when it is not provided
            prompt_tokens = self._num_tokens_from_messages(
                credentials, prompt_messages, tools
            )
            completion_tokens = self._num_tokens_from_messages(
                credentials, [assistant_prompt_message]
            )

        usage = self._calc_response_usage(
            model, credentials, prompt_tokens, completion_tokens,
        )

        return LLMResult(
            model=model,
            prompt_messages=prompt_messages,
            message=assistant_prompt_message,
            usage=usage,
            system_fingerprint=None,
        )

    def _handle_responses_block_as_stream(
        self,
        block_result: LLMResult,
        prompt_messages: list[PromptMessage],
        stop: Optional[list[str]] = None,
    ) -> Generator[LLMResultChunk, None, None]:
        """Wrap a non-streaming Responses LLMResult as a one-chunk generator.

        Used when an oN-pro model (which does not support streaming) is
        requested with ``stream=True``: the blocking result is re-emitted as a
        single chunk so the caller still receives a streaming interface.

        ``stop`` is intentionally NOT re-applied here: ``_handle_responses_response``
        already applied it to the message text (isolated from the ``think``
        block so reasoning is never truncated), so re-cutting the combined
        content would corrupt the ``think`` wrapper. ``stop`` is accepted and
        ignored for signature parity.
        """
        text = cast(str, block_result.message.content or "")
        yield LLMResultChunk(
            model=block_result.model,
            prompt_messages=prompt_messages,
            system_fingerprint=block_result.system_fingerprint,
            delta=LLMResultChunkDelta(
                index=0,
                message=AssistantPromptMessage(
                    content=text or "",
                    name=block_result.message.name,
                    tool_calls=block_result.message.tool_calls,
                ),
                finish_reason=(
                    "tool_calls" if block_result.message.tool_calls else "stop"
                ),
                usage=block_result.usage,
            ),
        )

    def _handle_responses_stream_response(
        self,
        model: str,
        credentials: dict,
        response: Stream[ResponseStreamEvent],
        prompt_messages: list[PromptMessage],
        tools: Optional[list[PromptMessageTool]] = None,
        stop: Optional[list[str]] = None,
    ) -> Generator:
        """Handle streaming Responses API responses."""
        full_text = ""
        index = 0
        is_reasoning = False

        # Client-side stop enforcement state. The Responses API has no stop
        # parameter, so sequences are matched on accumulated output text.
        # A tail of (longest sequence - 1) characters is held back so a
        # sequence split across deltas is still caught before emission.
        stop_sequences = [s for s in (stop or []) if s]
        stop_hit = False
        pending = ""
        holdback = max((len(s) for s in stop_sequences), default=1) - 1

        # Real usage / terminal status captured from terminal events (B4).
        real_usage: Optional[tuple[int, int]] = None
        terminal_status: Optional[str] = None
        error_message = ""

        # Tool call assembly state.
        pending_tool_calls: dict[str, dict] = {}
        current_tool_call: Optional[str] = None
        emitted_tool_calls: list[AssistantPromptMessage.ToolCall] = []

        def _text_chunk(text: str) -> Optional[LLMResultChunk]:
            nonlocal full_text, index
            if not text:
                return None
            full_text += text
            message = AssistantPromptMessage(content=text, tool_calls=[])
            result_chunk = LLMResultChunk(
                model=model,
                prompt_messages=prompt_messages,
                system_fingerprint=None,
                delta=LLMResultChunkDelta(index=index, message=message),
            )
            index += 1
            return result_chunk

        def _feed_text(delta_text: str) -> list[LLMResultChunk]:
            """Route an output-text piece through closure + stop matching."""
            nonlocal is_reasoning, stop_hit, pending
            out: list[LLMResultChunk] = []
            if not delta_text:
                return out
            if is_reasoning:
                # Close the reasoning block before regular text.
                closing = "\n</think>"
                is_reasoning = False
                chunk = _text_chunk(closing)
                if chunk:
                    out.append(chunk)
            if stop_hit:
                # Swallow everything once a stop sequence matched.
                return out
            pending += delta_text
            cut = self._earliest_stop_cut(pending, stop_sequences)
            if cut != -1:
                emit_text, pending = pending[:cut], ""
                stop_hit = True
            elif len(pending) > holdback:
                if holdback > 0:
                    emit_text, pending = pending[:-holdback], pending[-holdback:]
                else:
                    emit_text, pending = pending, ""
            else:
                emit_text = ""
            if emit_text:
                chunk = _text_chunk(emit_text)
                if chunk:
                    out.append(chunk)
            return out

        def _flush_pending() -> Optional[LLMResultChunk]:
            """Emit held-back text before non-text output preserves order."""
            nonlocal pending
            if stop_hit or not pending:
                return None
            tail, pending = pending, ""
            return _text_chunk(tail)

        for chunk_event in response:
            event_type = getattr(chunk_event, 'type', '')

            if event_type == 'response.reasoning_summary_text.delta':
                # Reasoning summary delta - wrap with THINK_OPEN tags
                delta_text = getattr(chunk_event, 'delta', '') or ''
                if not delta_text:
                    continue
                if is_reasoning:
                    out = delta_text
                else:
                    is_reasoning = True
                    out = "<think>\n" + delta_text
                emitted = _text_chunk(out)
                if emitted:
                    yield emitted

            elif event_type == 'response.output_text.delta':
                for emitted in _feed_text(
                    getattr(chunk_event, 'delta', '') or ''
                ):
                    yield emitted

            elif event_type == 'response.output_item.added':
                item = getattr(chunk_event, 'item', None)
                if item and hasattr(item, 'type'):
                    item_type = getattr(item, 'type', '')
                    if item_type == 'function_call':
                        function_name = getattr(item, 'name', '')
                        call_id = getattr(item, 'call_id', '')
                        if function_name and call_id:
                            pending_tool_calls[call_id] = {
                                'id': call_id,
                                'name': function_name,
                                'arguments': '',
                            }
                            current_tool_call = call_id

            elif event_type == 'response.function_call_arguments.delta':
                delta_args = getattr(chunk_event, 'delta', '') or ''
                if current_tool_call and current_tool_call in pending_tool_calls:
                    pending_tool_calls[current_tool_call]['arguments'] += delta_args

            elif event_type == 'response.function_call_arguments.done':
                call_id = getattr(chunk_event, 'item_id', '')
                final_args = getattr(chunk_event, 'arguments', '')
                if call_id and call_id in pending_tool_calls:
                    pending_tool_calls[call_id]['arguments'] = final_args

            elif event_type == 'response.output_item.done':
                item = getattr(chunk_event, 'item', None)
                if item and hasattr(item, 'type'):
                    item_type = getattr(item, 'type', '')
                    if item_type == 'function_call':
                        # Text preceding the call must not jump behind it.
                        flushed = _flush_pending()
                        if flushed:
                            yield flushed
                        # Close an open reasoning block BEFORE tool output.
                        if is_reasoning:
                            closing = "\n</think>"
                            is_reasoning = False
                            emitted = _text_chunk(closing)
                            if emitted:
                                yield emitted
                        function_name = getattr(item, 'name', '')
                        function_args = getattr(item, 'arguments', '')
                        call_id = getattr(item, 'call_id', '')
                        if call_id in pending_tool_calls:
                            final_args = (
                                pending_tool_calls[call_id]['arguments']
                                or function_args
                            )
                        else:
                            final_args = function_args
                        if function_name:
                            tool_call = AssistantPromptMessage.ToolCall(
                                id=call_id,
                                type="function",
                                function=AssistantPromptMessage.ToolCall.ToolCallFunction(
                                    name=function_name,
                                    arguments=final_args or "{}",
                                ),
                            )
                            assistant_prompt_message = AssistantPromptMessage(
                                content="",
                                tool_calls=[tool_call],
                            )
                            yield LLMResultChunk(
                                model=model,
                                prompt_messages=prompt_messages,
                                system_fingerprint=None,
                                delta=LLMResultChunkDelta(
                                    index=index,
                                    message=assistant_prompt_message,
                                ),
                            )
                            index += 1
                            emitted_tool_calls.append(tool_call)
                            pending_tool_calls.pop(call_id, None)
                            if call_id == current_tool_call:
                                current_tool_call = None

            elif event_type in ('response.completed', 'response.incomplete'):
                resp = getattr(chunk_event, 'response', None)
                usage_obj = getattr(resp, 'usage', None)
                if usage_obj is not None:
                    input_tokens = (
                        getattr(usage_obj, 'input_tokens', None)
                        or getattr(usage_obj, 'prompt_tokens', 0)
                        or 0
                    )
                    output_tokens = (
                        getattr(usage_obj, 'output_tokens', None)
                        or getattr(usage_obj, 'completion_tokens', 0)
                        or 0
                    )
                    real_usage = (int(input_tokens), int(output_tokens))
                terminal_status = (
                    'completed'
                    if event_type == 'response.completed'
                    else 'incomplete'
                )

            elif event_type == 'response.failed':
                terminal_status = 'failed'
                failed_response = getattr(chunk_event, 'response', None)
                error_obj = getattr(failed_response, 'error', None)
                error_message = str(
                    getattr(error_obj, 'message', '') or error_obj or 'response failed'
                )

            elif event_type == 'error':
                terminal_status = 'failed'
                error_message = str(
                    getattr(chunk_event, 'message', '')
                    or getattr(chunk_event, 'error', '')
                    or 'stream error'
                )

            elif hasattr(chunk_event, 'delta') and hasattr(
                chunk_event.delta, 'text'
            ):
                # Alternative formats share the text pipeline.
                for emitted in _feed_text(chunk_event.delta.text or ""):
                    yield emitted

        # Flush any held-back tail when no stop sequence matched.
        flushed = _flush_pending()
        if flushed:
            yield flushed
        # Never leave a synthetic reasoning block unclosed.
        if is_reasoning:
            closing = "\n</think>"
            is_reasoning = False
            emitted = _text_chunk(closing)
            if emitted:
                yield emitted

        if terminal_status == 'failed':
            raise InvokeBadRequestError(
                f"Azure OpenAI Responses stream failed: {error_message}"
            )

        # Prefer real usage reported by the API; fall back to estimates only
        # when the terminal event did not carry it.
        if real_usage is not None:
            prompt_tokens, completion_tokens = real_usage
        else:
            prompt_tokens = self._num_tokens_from_messages(
                credentials, prompt_messages, tools
            )
            completion_tokens = self._num_tokens_from_messages(
                credentials,
                [
                    AssistantPromptMessage(
                        content=full_text,
                        tool_calls=list(emitted_tool_calls),
                    )
                ],
            )
        usage = self._calc_response_usage(
            model, credentials, prompt_tokens, completion_tokens
        )
        finish_reason = "length" if terminal_status == "incomplete" else "stop"
        yield LLMResultChunk(
            model=model,
            prompt_messages=prompt_messages,
            system_fingerprint=None,
            delta=LLMResultChunkDelta(
                index=index,
                message=AssistantPromptMessage(content=""),
                finish_reason=finish_reason,
                usage=usage,
            ),
        )

    def _handle_chat_block_as_stream_response(
        self,
        block_result: LLMResult,
        prompt_messages: list[PromptMessage],
        stop: Optional[list[str]] = None,
    ) -> Generator[LLMResultChunk, None, None]:
        """
        Handle llm chat response

        :param model: model name
        :param credentials: credentials
        :param response: response
        :param prompt_messages: prompt messages
        :param tools: tools for tool calling
        :param stop: stop words
        :return: llm response chunk generator
        """
        text = cast(str, block_result.message.content or "")
        if stop:
            stop_sequences = [s for s in stop if s]
            cut = self._earliest_stop_cut(text, stop_sequences)
            if cut != -1:
                text = text[:cut]
        yield LLMResultChunk(
            model=block_result.model,
            prompt_messages=prompt_messages,
            system_fingerprint=block_result.system_fingerprint,
            delta=LLMResultChunkDelta(
                index=0,
                message=AssistantPromptMessage(
                    content=text or "",
                    name=block_result.message.name,
                    tool_calls=block_result.message.tool_calls,
                ),
                finish_reason="stop",
                usage=block_result.usage,
            ),
        )

    def _clear_illegal_prompt_messages(
        self, model: str, prompt_messages: list[PromptMessage]
    ) -> list[PromptMessage]:
        """
        Clear illegal prompt messages for OpenAI API

        :param model: model name
        :param prompt_messages: prompt messages
        :return: cleaned prompt messages
        """
        checklist = ["gpt-4-turbo", "gpt-4-turbo-2024-04-09"]
        if model.lower() in checklist:
            user_message_count = len(
                [m for m in prompt_messages if isinstance(m, UserPromptMessage)]
            )
            if user_message_count > 1:
                for prompt_message in prompt_messages:
                    if isinstance(prompt_message, UserPromptMessage):
                        if isinstance(prompt_message.content, list):
                            prompt_message.content = "\n".join(
                                [
                                    item.data
                                    if item.type == PromptMessageContentType.TEXT
                                    else "[IMAGE]"
                                    if item.type == PromptMessageContentType.IMAGE
                                    else ""
                                    for item in prompt_message.content
                                ]
                            )
        if model.lower().startswith(("o1", "o3", "o4")):
            system_message_count = len(
                [m for m in prompt_messages if isinstance(m, SystemPromptMessage)]
            )
            if system_message_count > 0:
                new_prompt_messages = []
                for prompt_message in prompt_messages:
                    if isinstance(prompt_message, SystemPromptMessage):
                        prompt_message = UserPromptMessage(
                            content=prompt_message.content, name=prompt_message.name
                        )
                    new_prompt_messages.append(prompt_message)
                prompt_messages = new_prompt_messages
        return prompt_messages

    def _handle_chat_generate_response(
        self,
        model: str,
        credentials: dict,
        response: ChatCompletion,
        prompt_messages: list[PromptMessage],
        tools: Optional[list[PromptMessageTool]] = None,
    ):
        assistant_message = response.choices[0].message
        assistant_message_tool_calls = assistant_message.tool_calls
        tool_calls = []
        self._update_tool_calls(
            tool_calls=tool_calls, tool_calls_response=assistant_message_tool_calls
        )
        content = ""
        # model_extra is None on plain completions; reasoning may also
        # arrive as a direct attribute depending on the provider.
        reasoning_content = (
            (getattr(assistant_message, "model_extra", None) or {}).get(
                "reasoning_content"
            )
            or getattr(assistant_message, "reasoning_content", None)
        )
        if reasoning_content:
            content += (
                "<think>\n" + reasoning_content + "\n</think>"
            )
        content += assistant_message.content or ""

        assistant_prompt_message = AssistantPromptMessage(
            content=content, tool_calls=tool_calls
        )
        if response.usage:
            prompt_tokens = response.usage.prompt_tokens
            completion_tokens = response.usage.completion_tokens
        else:
            prompt_tokens = self._num_tokens_from_messages(
                credentials, prompt_messages, tools
            )
            completion_tokens = self._num_tokens_from_messages(
                credentials, [assistant_prompt_message]
            )
        usage = self._calc_response_usage(
            model, credentials, prompt_tokens, completion_tokens
        )
        result = LLMResult(
            model=response.model or model,
            prompt_messages=prompt_messages,
            message=assistant_prompt_message,
            usage=usage,
            system_fingerprint=response.system_fingerprint,
        )
        return result

    def _handle_chat_generate_stream_response(
        self,
        model: str,
        credentials: dict,
        response: Stream[ChatCompletionChunk],
        prompt_messages: list[PromptMessage],
        tools: Optional[list[PromptMessageTool]] = None,
    ):
        is_reasoning = False
        index = 0
        real_model = model
        system_fingerprint = None
        completion = ""
        tool_calls = []
        tool_calls_emitted = False
        prompt_tokens = 0
        completion_tokens = 0
        has_usage = False
        for chunk in response:
            if len(chunk.choices) == 0:
                if chunk.usage:
                    prompt_tokens = chunk.usage.prompt_tokens
                    completion_tokens = chunk.usage.completion_tokens
                    has_usage = True
                continue
            delta = chunk.choices[0]
            if delta.delta is None:
                continue
            tools_before = len(tool_calls)
            self._update_tool_calls(
                tool_calls=tool_calls, tool_calls_response=delta.delta.tool_calls
            )
            # Sparse padding may create placeholder entries; give them a
            # stable synthetic id so downstream never sees an empty one.
            for _i, _tc in enumerate(tool_calls):
                if not _tc.id:
                    _tc.id = f"call-{_i}"
            raw_content = delta.delta.content or ""
            reasoning_content = getattr(delta.delta, "reasoning_content", None)
            new_tools = len(tool_calls) > tools_before
            # Fresh per-delta accumulators: never carry stale pieces.
            pieces: list[str] = []
            if reasoning_content:
                # Reasoning streams WITHOUT tool payload attached, so a
                # same-delta tool transition stays correctly ordered.
                reasoning_pieces: list[str] = []
                if not is_reasoning:
                    reasoning_pieces.append("<think>\n")
                    is_reasoning = True
                reasoning_pieces.append(reasoning_content)
                content = "".join(reasoning_pieces)
                completion += content
                yield LLMResultChunk(
                    model=chunk.model,
                    prompt_messages=prompt_messages,
                    system_fingerprint=chunk.system_fingerprint,
                    delta=LLMResultChunkDelta(
                        index=index,
                        message=AssistantPromptMessage(
                            content=content, tool_calls=[]
                        ),
                    ),
                )
                index += 1
            if raw_content:
                pieces.append(raw_content)
            # Any visible output - text now, or same-delta tool activity -
            # closes an open wrapper as its own standalone chunk.
            if is_reasoning and (raw_content or new_tools):
                closing_content = "\n</think>"
                is_reasoning = False
                completion += closing_content
                yield LLMResultChunk(
                    model=chunk.model,
                    prompt_messages=prompt_messages,
                    system_fingerprint=chunk.system_fingerprint,
                    delta=LLMResultChunkDelta(
                        index=index,
                        message=AssistantPromptMessage(
                            content=closing_content
                        ),
                    ),
                )
                index += 1
            if delta.finish_reason is None and not any(p for p in pieces):
                continue
            content = "".join(pieces)
            # Tool calls are emitted once, complete, on the finishing chunk.
            # Consumers such as the agent strategies collect tool calls from
            # every chunk, so sending the accumulating list earlier produced
            # duplicate and half-streamed calls in the next request.
            emit_tool_calls = delta.finish_reason is not None and not tool_calls_emitted
            if emit_tool_calls and tool_calls:
                tool_calls_emitted = True
            assistant_prompt_message = AssistantPromptMessage(
                content=content, tool_calls=list(tool_calls) if emit_tool_calls else []
            )
            real_model = chunk.model
            system_fingerprint = chunk.system_fingerprint
            completion += content
            yield LLMResultChunk(
                model=real_model,
                prompt_messages=prompt_messages,
                system_fingerprint=system_fingerprint,
                delta=LLMResultChunkDelta(
                    index=index, message=assistant_prompt_message
                ),
            )
            index += 1
        if is_reasoning:
            closing_content = "\n</think>"
            completion += closing_content
            yield LLMResultChunk(
                model=real_model,
                prompt_messages=prompt_messages,
                system_fingerprint=system_fingerprint,
                delta=LLMResultChunkDelta(
                    index=index,
                    message=AssistantPromptMessage(content=closing_content),
                ),
            )
            index += 1
        if tool_calls and not tool_calls_emitted:
            # The stream ended without a finish_reason chunk; still hand the
            # accumulated tool calls over exactly once.
            tool_calls_emitted = True
            yield LLMResultChunk(
                model=real_model,
                prompt_messages=prompt_messages,
                system_fingerprint=system_fingerprint,
                delta=LLMResultChunkDelta(
                    index=index,
                    message=AssistantPromptMessage(
                        content="", tool_calls=list(tool_calls)
                    ),
                ),
            )
            index += 1
        if not has_usage:
            prompt_tokens = self._num_tokens_from_messages(
                credentials, prompt_messages, tools
            )
            full_assistant_prompt_message = AssistantPromptMessage(
                content=completion,
                tool_calls=list(tool_calls),
            )
            completion_tokens = self._num_tokens_from_messages(
                credentials, [full_assistant_prompt_message]
            )
        usage = self._calc_response_usage(
            model, credentials, prompt_tokens, completion_tokens
        )

        yield LLMResultChunk(
            model=real_model,
            prompt_messages=prompt_messages,
            system_fingerprint=system_fingerprint,
            delta=LLMResultChunkDelta(
                index=index,
                message=AssistantPromptMessage(content=""),
                finish_reason="stop",
                usage=usage,
            ),
        )

    @staticmethod
    def _earliest_stop_cut(text: str, stop_sequences: list[str]) -> int:
        """Index of the earliest literal stop-sequence occurrence (-1 if none).

        Literal matching (str.find), NOT regex: dify's enforce_stop_tokens
        joins sequences with '|' into a pattern, so metacharacters such as
        '.' or '[' would change semantics or raise. Streaming and blocking
        paths must agree.
        """
        cut = -1
        for seq in stop_sequences:
            pos = text.find(seq)
            if pos != -1 and (cut == -1 or pos < cut):
                cut = pos
        return cut

    @staticmethod
    def _update_tool_calls(
        tool_calls: list[AssistantPromptMessage.ToolCall],
        tool_calls_response: Optional[
            Sequence[ChatCompletionMessageToolCall | ChoiceDeltaToolCall]
        ],
    ) -> None:
        if tool_calls_response:
            for response_tool_call in tool_calls_response:
                if isinstance(response_tool_call, ChatCompletionMessageToolCall):
                    function = AssistantPromptMessage.ToolCall.ToolCallFunction(
                        name=response_tool_call.function.name,
                        arguments=response_tool_call.function.arguments,
                    )
                    tool_call = AssistantPromptMessage.ToolCall(
                        id=response_tool_call.id,
                        type=response_tool_call.type,
                        function=function,
                    )
                    tool_calls.append(tool_call)
                elif isinstance(response_tool_call, ChoiceDeltaToolCall):
                    # Deltas are sparse: any subset of id/type/function can
                    # arrive first. Pad placeholders up to the index and
                    # merge instead of asserting provider completeness.
                    delta_index = response_tool_call.index
                    while len(tool_calls) <= delta_index:
                        tool_calls.append(
                            AssistantPromptMessage.ToolCall(
                                id="",
                                type="function",
                                function=AssistantPromptMessage.ToolCall.ToolCallFunction(
                                    name="", arguments=""
                                ),
                            )
                        )
                    target = tool_calls[delta_index]
                    target.id = response_tool_call.id or target.id
                    target.type = response_tool_call.type or target.type
                    if response_tool_call.function:
                        target.function.name = (
                            response_tool_call.function.name
                            or target.function.name
                        )
                        target.function.arguments += (
                            response_tool_call.function.arguments or ""
                        )

    @staticmethod
    def _convert_prompt_message_to_dict(message: PromptMessage):
        if isinstance(message, UserPromptMessage):
            message = cast(UserPromptMessage, message)
            if isinstance(message.content, str):
                message_dict = {"role": "user", "content": message.content}
            else:
                sub_messages = []
                assert message.content is not None
                for message_content in message.content:
                    if message_content.type == PromptMessageContentType.TEXT:
                        message_content = cast(
                            TextPromptMessageContent, message_content
                        )
                        sub_message_dict = {
                            "type": "text",
                            "text": message_content.data,
                        }
                        sub_messages.append(sub_message_dict)
                    elif message_content.type == PromptMessageContentType.IMAGE:
                        message_content = cast(
                            ImagePromptMessageContent, message_content
                        )
                        sub_message_dict = {
                            "type": "image_url",
                            "image_url": {
                                "url": message_content.data,
                                "detail": message_content.detail.value,
                            },
                        }
                        sub_messages.append(sub_message_dict)
                    elif message_content.type == PromptMessageContentType.AUDIO:
                        message_content = cast(
                            AudioPromptMessageContent, message_content
                        )
                        sub_message_dict = {
                            "type": "input_audio",
                            "input_audio": {
                                "data": message_content.base64_data,
                                "format": message_content.format,
                            },
                        }
                        sub_messages.append(sub_message_dict)
                message_dict = {"role": "user", "content": sub_messages}
        elif isinstance(message, AssistantPromptMessage):
            message_dict = {"role": "assistant", "content": message.content}
            if message.tool_calls:
                message_dict["tool_calls"] = [
                    tool_call.model_dump(mode="json")
                    for tool_call in message.tool_calls
                ]
        elif isinstance(message, SystemPromptMessage):
            message = cast(SystemPromptMessage, message)
            message_dict = {"role": "system", "content": message.content}
        elif isinstance(message, ToolPromptMessage):
            message = cast(ToolPromptMessage, message)
            message_dict = {
                "role": "tool",
                "name": message.name,
                "content": message.content,
                "tool_call_id": message.tool_call_id,
            }
        else:
            raise ValueError(f"Got unknown type {message}")
        if message.name:
            message_dict["name"] = message.name
        return message_dict

    def _num_tokens_from_string(
        self,
        credentials: dict,
        text: str,
        tools: Optional[list[PromptMessageTool]] = None,
    ) -> int:
        try:
            encoding = tiktoken.encoding_for_model(
                self._effective_base_model_name(credentials)
            )
        except KeyError:
            encoding = tiktoken.get_encoding("o200k_base")
        num_tokens = len(encoding.encode(text))
        if tools:
            num_tokens += self._num_tokens_for_tools(encoding, tools)
        return num_tokens

    def _num_tokens_from_messages(
        self,
        credentials: dict,
        messages: list[PromptMessage],
        tools: Optional[list[PromptMessageTool]] = None,
    ) -> int:
        """Calculate num tokens for gpt-3.5-turbo and gpt-4 with tiktoken package.

        Official documentation: https://github.com/openai/openai-cookbook/blob/
        main/examples/How_to_format_inputs_to_ChatGPT_models.ipynb"""
        model = self._effective_base_model_name(credentials)
        if model.startswith(
            ("o1", "o3", "o4", "gpt-4.1", "gpt-4.5", "gpt-5", "gpt-6")
        ):
            model = "gpt-4o"
        try:
            encoding = tiktoken.encoding_for_model(model)
        except KeyError:
            logger.warning("Warning: model not found. Using o200k_base encoding.")
            encoding_name = "o200k_base"
            encoding = tiktoken.get_encoding(encoding_name)
        if model.startswith("gpt-35-turbo-0301"):
            tokens_per_message = 4
            tokens_per_name = -1
        elif (
            model.startswith("gpt-35-turbo")
            or model.startswith("gpt-4")
            or model.startswith(("o1", "o3", "o4"))
            or model.startswith(("gpt-5", "gpt-6"))
            or model.startswith("grok")
        ):
            tokens_per_message = 3
            tokens_per_name = 1
        else:
            # Unknown/custom family: standard chat framing (3 per message,
            # 1 per name) so custom models never crash token counting.
            tokens_per_message = 3
            tokens_per_name = 1
        num_tokens = 0
        messages_dict = [self._convert_prompt_message_to_dict(m) for m in messages]
        image_details: list[dict] = []
        for message in messages_dict:
            num_tokens += tokens_per_message
            for key, value in message.items():
                if key == "tool_calls":
                    # Account on the pristine list: flattening below
                    # replaces list values with text and loses them.
                    for tool_call in value:
                        assert isinstance(tool_call, dict)
                        for t_key, t_value in tool_call.items():
                            num_tokens += len(encoding.encode(t_key))
                            if t_key == "function":
                                for f_key, f_value in t_value.items():
                                    num_tokens += len(encoding.encode(f_key))
                                    num_tokens += len(encoding.encode(f_value))
                            else:
                                num_tokens += len(encoding.encode(str(t_value)))
                    continue
                if isinstance(value, list):
                    text = ""
                    for item in value:
                        if isinstance(item, dict):
                            if item["type"] == "text":
                                text += item["text"]
                            elif item["type"] == "image_url":
                                image_details.append(item["image_url"])
                    value = text
                num_tokens += len(encoding.encode(str(value)))
                if key == "name":
                    num_tokens += tokens_per_name
        num_tokens += 3
        if tools:
            num_tokens += self._num_tokens_for_tools(encoding, tools)
        if len(image_details) > 0:
            num_tokens += self._num_tokens_from_images(
                image_details=image_details,
                base_model_name=self._effective_base_model_name(credentials),
            )
        return num_tokens

    @staticmethod
    def _num_tokens_for_tools(
        encoding: tiktoken.Encoding, tools: list[PromptMessageTool]
    ) -> int:
        num_tokens = 0
        for tool in tools:
            num_tokens += len(encoding.encode("type"))
            num_tokens += len(encoding.encode("function"))
            num_tokens += len(encoding.encode("name"))
            num_tokens += len(encoding.encode(tool.name))
            num_tokens += len(encoding.encode("description"))
            num_tokens += len(encoding.encode(tool.description))
            parameters = tool.parameters
            num_tokens += len(encoding.encode("parameters"))
            if "title" in parameters:
                num_tokens += len(encoding.encode("title"))
                num_tokens += len(encoding.encode(parameters["title"]))
            if "type" in parameters:
                num_tokens += len(encoding.encode("type"))
                num_tokens += len(encoding.encode(parameters["type"]))
            if "properties" in parameters:
                num_tokens += len(encoding.encode("properties"))
                for key, value in parameters["properties"].items():
                    num_tokens += len(encoding.encode(key))
                    for field_key, field_value in value.items():
                        num_tokens += len(encoding.encode(field_key))
                        if field_key == "enum":
                            for enum_field in field_value:
                                num_tokens += 3
                                num_tokens += len(encoding.encode(enum_field))
                        else:
                            num_tokens += len(encoding.encode(field_key))
                            num_tokens += len(encoding.encode(str(field_value)))
            if "required" in parameters:
                num_tokens += len(encoding.encode("required"))
                for required_field in parameters["required"]:
                    num_tokens += 3
                    num_tokens += len(encoding.encode(required_field))
        return num_tokens

    @staticmethod
    def _get_ai_model_entity(base_model_name: str, model: str):
        for ai_model_entity in LLM_BASE_MODELS:
            if ai_model_entity.base_model_name == base_model_name:
                ai_model_entity_copy = copy.deepcopy(ai_model_entity)
                ai_model_entity_copy.entity.model = model
                ai_model_entity_copy.entity.label.en_us = model
                ai_model_entity_copy.entity.label.zh_hans = model
                return ai_model_entity_copy

    @staticmethod
    def _effective_base_model_name(credentials: dict) -> str:
        """The base-model family that drives routing/parameters.

        For the ``Custom`` option the user types the underlying family
        (e.g. ``gpt-6``) in ``custom_base_model_name``; the deployment name
        (the ``model`` field) is never used for routing. Returns a
        lowercase name so every downstream family check (prompt cleanup,
        image token counting, routing) is case-insensitive by construction.
        """
        base = (credentials.get("base_model_name") or "").strip()
        if base.lower() == _CUSTOM_BASE_MODEL.lower():
            custom = (credentials.get("custom_base_model_name") or "").strip()
            return (custom or base).lower()
        return base.lower()

    @classmethod
    def _build_custom_model_entity(
        cls, model: str, credentials: dict
    ) -> AIModelEntity:
        """Conservative synthetic schema for a user-typed base model.

        No unverified capabilities are advertised beyond chat + agent-thought +
        tool-calling (standard for current reasoning/frontier families); the
        user can override context size and the max-token bound via the Custom
        credential fields. Non-numeric inputs fall back to the defaults.
        """
        context_size = _coerce_positive_int(
            credentials.get("context_size"), _DEFAULT_CUSTOM_CONTEXT_SIZE
        )
        max_tokens = _coerce_positive_int(
            credentials.get("max_tokens"), _DEFAULT_CUSTOM_MAX_TOKENS
        )
        return AIModelEntity(
            model=model,
            label=I18nObject(en_us=model, zh_hans=model),
            model_type=ModelType.LLM,
            features=[
                ModelFeature.AGENT_THOUGHT,
                ModelFeature.MULTI_TOOL_CALL,
                ModelFeature.STREAM_TOOL_CALL,
            ],
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            model_properties={
                ModelPropertyKey.MODE: LLMMode.CHAT.value,
                ModelPropertyKey.CONTEXT_SIZE: context_size,
            },
            parameter_rules=[
                # Generic parameter set for API-version-modern deployments.
                # The invoke handlers apply only what the active route
                # supports (Responses vs chat), so no model-family metadata
                # is required to expose these safely.
                ParameterRule(
                    name="response_format",
                    label=I18nObject(zh_hans="回复格式", en_us="response_format"),
                    type="string",
                    help=I18nObject(
                        zh_hans="指定模型必须输出的格式",
                        en_us="specifying the format that the model must output",
                    ),
                    required=False,
                    options=["text", "json_object", "json_schema"],
                ),
                ParameterRule(
                    name="json_schema",
                    label=I18nObject(en_us="JSON Schema"),
                    type="text",
                    help=I18nObject(
                        zh_hans="设置返回的json schema，llm将按照它返回",
                        en_us="Set a response json schema will ensure LLM to adhere it.",
                    ),
                    required=False,
                ),
                ParameterRule(
                    name="reasoning_effort",
                    label=I18nObject(zh_hans="推理工作", en_us="reasoning_effort"),
                    type="string",
                    help=I18nObject(
                        zh_hans="限制推理模型的推理工作。支持 none、low、medium、high、xhigh、max。",
                        en_us="Constrains effort on reasoning for reasoning models. "
                        "Supported values: none, low, medium, high, xhigh, max.",
                    ),
                    required=False,
                    options=["none", "low", "medium", "high", "xhigh", "max"],
                ),
                ParameterRule(
                    name="reasoning_summary",
                    label=I18nObject(zh_hans="推理摘要", en_us="reasoning_summary"),
                    type="string",
                    help=I18nObject(
                        zh_hans="模型执行推理的摘要。",
                        en_us="A summary of the reasoning performed by the model. ",
                    ),
                    required=False,
                    options=["auto", "concise", "detailed"],
                ),
                ParameterRule(
                    name="verbosity",
                    label=I18nObject(zh_hans="详细程度", en_us="verbosity"),
                    type="string",
                    help=I18nObject(
                        zh_hans="约束模型响应的详细程度。较低的值将产生更简洁的响应，"
                        "而较高的值将产生更详细的响应。支持的值包括low、medium和high",
                        en_us="Constrains the verbosity of the model's response. "
                        "Lower values will result in more concise responses, "
                        "while higher values will result in more verbose responses. "
                        "Currently supported values are low, medium, and high",
                    ),
                    required=False,
                    options=["low", "medium", "high"],
                ),
                _get_max_tokens(
                    default=min(4096, max_tokens), min_val=1, max_val=max_tokens
                ),
            ],
        )

    @staticmethod
    def _is_custom_selection(credentials: dict) -> bool:
        return str(credentials.get("base_model_name") or "").strip().lower() == (
            _CUSTOM_BASE_MODEL.lower()
        )

    def _apply_custom_overrides(self, entity: AIModelEntity, credentials: dict) -> AIModelEntity:
        """Apply the Custom ``context_size``/``max_tokens`` overrides to a
        deep copy of a curated entity, preserving VISION/pricing/parameter
        rules. Only used when ``base_model_name`` is ``Custom``."""
        context_size = _coerce_positive_int(
            credentials.get("context_size"), _DEFAULT_CUSTOM_CONTEXT_SIZE
        )
        max_tokens = _coerce_positive_int(
            credentials.get("max_tokens"), _DEFAULT_CUSTOM_MAX_TOKENS
        )
        entity.model_properties[ModelPropertyKey.CONTEXT_SIZE] = context_size
        for rule in entity.parameter_rules:
            if rule.name in ("max_tokens", "max_completion_tokens"):
                rule.max = max_tokens
                rule.default = min(rule.default or 4096, max_tokens)
                if rule.min is not None and rule.min > max_tokens:
                    rule.min = 1
        return entity

    def _resolve_model_entity(self, model: str, credentials: dict):
        """Like ``_get_ai_model_entity`` but never returns None for a usable
        ``Custom``/unknown base model.

        When the user picked ``Custom`` and the typed family is already in the
        catalog, the curated entity is deep-copied and the Custom
        ``context_size``/``max_tokens`` overrides are applied on top — so
        the user's configuration takes effect while the curated capabilities,
        pricing and parameter rules are preserved. Unknown families fall back
        to the synthetic entity."""
        base_model_name = self._effective_base_model_name(credentials)
        entity = self._get_ai_model_entity(base_model_name, model)
        if entity is not None:
            if self._is_custom_selection(credentials):
                return SimpleNamespace(
                    base_model_name=base_model_name,
                    entity=self._apply_custom_overrides(entity.entity, credentials),
                )
            return entity
        custom_entity = self._build_custom_model_entity(model, credentials)
        return SimpleNamespace(base_model_name=base_model_name, entity=custom_entity)

    def _get_image_patches(self, n: int) -> float:
        return (n + 32 - 1) // 32

    # This algorithm is based on https://platform.openai.com/docs/guides/images-vision?api-mode=chat#calculating-costs
    def _num_tokens_from_images(
        self, base_model_name: str, image_details: list[dict]
    ) -> int:
        num_tokens: int = 0
        base_tokens: int = 0
        tile_tokens: int = 0
        name = (base_model_name or "").lower()

        if name.startswith("gpt-4o-mini"):
            base_tokens = 2833
            tile_tokens = 5667
        elif name.startswith(("gpt-4o", "gpt-4.1", "gpt-4.5", "gpt-5", "gpt-6")):
            base_tokens = 85
            tile_tokens = 170
        elif name.startswith(("o1", "o3", "o1-pro")):
            base_tokens = 75
            tile_tokens = 150

        for image_detail in image_details:
            detail = ""
            url = ""
            if isinstance(image_detail, dict):
                detail = str(image_detail.get("detail") or "")
                url = image_detail.get("url") or ""
            low_detail = detail == "low"
            fallback_cost = 85 if low_detail else 765  # base + 4x170 tiles
            if not isinstance(url, str) or not url.startswith("data:"):
                # Remote URL: dimensions unknown. Never fetch during
                # token estimation; use a conservative fixed cost.
                num_tokens += fallback_cost
                continue
            try:
                base64_str = url.split(",", 1)[1]
                image_data = base64.b64decode(base64_str)
                image = Image.open(io.BytesIO(image_data))
                width, height = image.size
            except Exception:
                logger.warning(
                    "Failed to decode image data for token estimation;"
                    " using conservative estimate."
                )
                num_tokens += fallback_cost
                continue

            if name.startswith(("gpt-4.1-mini", "gpt-4.1-nano", "o4-mini")):
                width_patches = self._get_image_patches(width)
                height_patches = self._get_image_patches(height)
                cap = 1536

                tokens = width_patches * height_patches

                if tokens > cap:
                    shrink_factor = math.sqrt(cap * 32**2 / (width * height))

                    new_width = width * shrink_factor
                    new_height = height * shrink_factor

                    w_patches = int(new_width / 32)
                    h_patches = int(new_height / 32)

                    tokens = w_patches * h_patches

                if name.startswith("o4-mini"):
                    num_tokens += int(tokens * 1.72)
                elif name.startswith("gpt-4.1-nano"):
                    num_tokens += int(tokens * 2.46)
                elif name.startswith("gpt-4.1-mini"):
                    num_tokens += int(tokens * 1.62)
            else:
                if low_detail:
                    # Regardless of input size, low detail images are a fixed cost.
                    num_tokens += 85
                else:
                    # Scale the image longest side to 2048px
                    if width > 2048 or height > 2048:
                        aspect_ratio = width / height
                        if aspect_ratio > 1:
                            width, height = 2048, int(2048 / aspect_ratio)
                        else:
                            width, height = int(2048 * aspect_ratio), 2048

                    # Further scale the image shortest side to 768px
                    if width >= height and height > 768:
                        width, height = int((768 / height) * width), 768
                    elif height > width and width > 768:
                        width, height = 768, int((768 / width) * height)

                    # Calculate the number of tiles
                    w_tiles = math.ceil(width / 512)
                    h_tiles = math.ceil(height / 512)
                    total_tiles = w_tiles * h_tiles

                    num_tokens += base_tokens + total_tiles * tile_tokens

        return num_tokens

    @staticmethod
    def _uses_responses_api(base_model_name: str) -> bool:
        return uses_responses_api(base_model_name)

    @staticmethod
    def _adapt_schema_for_structured_outputs(schema: dict) -> dict:
        """
        Responses API (Structured Outputs) requires all properties defined in
        an object schema to be listed in 'required'.

        Fields not in 'required' are treated as optional by converting their type
        to [original_type, "null"] following the OpenAI recommended approach, then
        adding them to 'required'. This allows the model to return null when the
        value is absent, emulating optional fields.

        Reference: https://developers.openai.com/api/docs/guides
                   /structured-outputs#supported-schemas

        Applied recursively to nested object schemas.
        """
        if not isinstance(schema, dict):
            return schema
        schema = dict(schema)
        schema_type = schema.get("type")

        # Handle arrays of objects by recursing into `items`
        is_array = schema_type == "array" or (
            isinstance(schema_type, list) and "array" in schema_type
        )
        if is_array and "items" in schema and isinstance(schema.get("items"), dict):
            schema["items"] = AzureOpenAILargeLanguageModel._adapt_schema_for_structured_outputs(schema["items"])

        # Handle objects
        is_object = schema_type == "object" or (
            isinstance(schema_type, list) and "object" in schema_type
        )
        if is_object and "properties" in schema:
            required = list(schema.get("required", []))
            new_properties = {}
            for key, prop in schema["properties"].items():
                prop = dict(prop)
                if key not in required:
                    # Convert fields not in 'required' to null union type to emulate optional
                    original_type = prop.get("type")
                    if original_type is None:
                        # No type specified: just add to required without type modification
                        pass
                    elif isinstance(original_type, list):
                        # Already an array: append "null" if not already present
                        if "null" not in original_type:
                            prop["type"] = original_type + ["null"]
                    else:
                        # String type: convert to array and add "null"
                        prop["type"] = [original_type, "null"]
                    required.append(key)
                # Recursively apply to nested schemas
                new_properties[key] = AzureOpenAILargeLanguageModel._adapt_schema_for_structured_outputs(prop)
            schema["properties"] = new_properties
            schema["required"] = required
        return schema

