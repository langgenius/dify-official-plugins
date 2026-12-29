import base64
import json
import logging
import os
import re
import tempfile
import time
from collections.abc import Generator, Iterator, Sequence
from contextlib import suppress
from decimal import Decimal
from typing import Optional, Union, Mapping, Any, Tuple, List, TypeVar

import requests
from dify_plugin.entities.model.llm import LLMResult, LLMResultChunk, LLMResultChunkDelta, LLMUsage
from dify_plugin.entities.model.message import (
    AssistantPromptMessage,
    PromptMessage,
    MultiModalPromptMessageContent,
    PromptMessageContent,
    ImagePromptMessageContent,
    TextPromptMessageContent,
    PromptMessageContentType,
    PromptMessageTool,
    SystemPromptMessage,
    ToolPromptMessage,
    UserPromptMessage,
    PromptMessageContentUnionTypes,
    PromptMessageRole,
)
from dify_plugin.errors.model import (
    CredentialsValidateFailedError,
    InvokeBadRequestError,
    InvokeConnectionError,
    InvokeError,
    InvokeServerUnavailableError,
)
from dify_plugin.interfaces.model.large_language_model import LargeLanguageModel
from google import genai
from google.genai import errors, types

from .utils import FileCache, UNSUPPORTED_DOCUMENT_TYPES, UNSUPPORTED_EXTENSIONS

file_cache = FileCache()

_MMC = TypeVar("_MMC", bound=MultiModalPromptMessageContent)

IMAGE_GENERATION_MODELS = {
    "gemini-2.0-flash-preview-image-generation",
    "gemini-2.5-flash-image-preview",
    "gemini-2.5-flash-image",
    "gemini-3-pro-image-preview",
    "gemini-3-pro-image",
    "gemini-3.1-flash-image",
    "gemini-3.1-flash-lite-image",
}
NO_SAMPLING_OR_PREFILL_MODELS = {"gemini-3.6-flash", "gemini-3.8-flash"}

# google-genai 3.x defaults to the v1 API path, but AIHubMix only exposes the
# Gemini proxy under /gemini/v1beta. Pin the version so SDK upgrades do not
# silently move requests to an endpoint the gateway returns 404 for.
GEMINI_API_VERSION = "v1beta"

DEFAULT_THOUGHT_SIGNATURE: bytes = b"skip_thought_signature_validator"
_SERVICE_TIER_PRICE_MULTIPLIERS = {
    "flex": Decimal("0.5"),
    "priority": Decimal("1.8"),
}


class GoogleLargeLanguageModel(LargeLanguageModel):
    is_thinking = None

    def _convert_messages_to_prompt(self, messages: list[PromptMessage]) -> str:
        """
        Format a list of messages into a full prompt for the Google model

        :param messages: List of PromptMessage to combine.
        :return: Combined string with necessary human_prompt and ai_prompt tags.
        """
        messages = messages.copy()
        text = "".join((self._convert_one_message_to_text(message) for message in messages))
        return text.rstrip()

    @staticmethod
    def _convert_tools_to_gemini_tool(tools: list[PromptMessageTool]) -> types.Tool:
        """
        Convert tool messages to google-genai's Tool Type.

        :param tools: tool messages
        :return: Gemini tools
        """
        function_declarations = []
        for tool in tools:
            properties = {}
            for key, value in tool.parameters.get("properties", {}).items():
                property_def = {"type": "STRING", "description": value.get("description", "")}
                if "enum" in value:
                    property_def["enum"] = value["enum"]
                properties[key] = property_def

            if properties:
                parameters = types.Schema(
                    type=types.Type.OBJECT,
                    properties=properties,
                    required=tool.parameters.get("required", []),
                )
            else:
                parameters = None

            functions = types.FunctionDeclaration(
                name=tool.name, parameters=parameters, description=tool.description
            )
            function_declarations.append(functions)

        return types.Tool(function_declarations=function_declarations)

    @staticmethod
    def _convert_one_message_to_text(message: PromptMessage) -> str:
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

    @staticmethod
    def _get_file_data(
            message_content: _MMC, file_server_url_prefix: str | None = None
    ) -> Tuple[bytes, str]:
        """
        Get file data and MIME type for inline processing.

        :param message_content: Message content
        :param file_server_url_prefix: File server URL prefix
        :return: (File data, MIME type)
        """
        if message_content.base64_data:
            file_content = base64.b64decode(message_content.base64_data)
        else:
            try:
                file_url = message_content.url
                if not file_url:
                    raise ValueError("File URL is missing in message content.")
                if file_server_url_prefix and not file_url.startswith(("http://", "https://")):
                    file_url = f"{file_server_url_prefix.rstrip('/')}/files{file_url.split('/files')[-1]}"
                if not file_url.startswith(("https://", "http://")):
                    raise ValueError("Set FILES_URL env first! Or provide an absolute URL.")
                response: requests.Response = requests.get(file_url)
                response.raise_for_status()
                file_content = response.content
            except requests.exceptions.RequestException as ex:
                raise ValueError(f"Failed to fetch data from url {file_url}") from ex
            except (ValueError, AttributeError) as ex:
                raise ValueError(f"Failed to process file URL: {message_content.url}") from ex

        pending_mime_type = message_content.mime_type

        with suppress(AttributeError, TypeError):
            if (
                    message_content.type == PromptMessageContentType.DOCUMENT
                    and message_content.format in ["md"]
            ):
                pending_mime_type = "text/markdown"

        return file_content, pending_mime_type

    @staticmethod
    def _upload_file_content_to_google(
            message_content: _MMC, genai_client: genai.Client, file_server_url_prefix: str | None = None
    ) -> Tuple[str, str]:

        key = f"{message_content.type.value}:{hash(message_content.data)}"
        if file_cache.exists(key):
            value = file_cache.get(key).split(";")
            return value[0], value[1]

        with tempfile.NamedTemporaryFile(delete=False) as temp_file:
            if message_content.base64_data:
                file_content = base64.b64decode(message_content.base64_data)
                temp_file.write(file_content)
            else:
                try:
                    file_url = message_content.url
                    if file_server_url_prefix:
                        file_url = f"{file_server_url_prefix.rstrip('/')}/files{message_content.url.split('/files')[-1]}"
                    if not file_url.startswith("https://") and not file_url.startswith("http://"):
                        raise ValueError("Set FILES_URL env first!")
                    response: requests.Response = requests.get(file_url)
                    response.raise_for_status()
                    temp_file.write(response.content)
                except Exception as ex:
                    raise ValueError(f"Failed to fetch data from url {file_url} {ex}")
            temp_file.flush()

        pending_mime_type = message_content.mime_type

        with suppress(AttributeError, TypeError):
            if (
                message_content.type == PromptMessageContentType.DOCUMENT
                and message_content.format in ["md"]
            ):
                pending_mime_type = "text/markdown"

        file = genai_client.files.upload(
            file=temp_file.name, config=types.UploadFileConfig(mime_type=pending_mime_type)
        )

        while file.state.name == "PROCESSING":
            time.sleep(5)
            file = genai_client.files.get(name=file.name)

        # google will delete your upload files in 2 days.
        file_cache.setex(key, 47 * 60 * 60, f"{file.uri};{file.mime_type}")

        try:
            os.unlink(temp_file.name)
        except PermissionError:
            # windows may raise permission error
            pass

        return file.uri, file.mime_type

    @staticmethod
    def _render_grounding_source(grounding_metadata: types.GroundingMetadata) -> str:
        """
        Render google search source links
        """
        if not grounding_metadata or not grounding_metadata.grounding_chunks:
            return ""
            
        result = "\n\n**Search Sources:**\n"
        for index, entry in enumerate(grounding_metadata.grounding_chunks, start=1):
            result += f"{index}. [{entry.web.title}]({entry.web.uri})\n"
        return result

    @property
    def _invoke_error_mapping(self) -> dict[type[InvokeError], list[type[Exception]]]:
        """
        Map model invoke error to unified error
        """
        return {
            InvokeConnectionError: [errors.APIError, errors.ClientError],
            InvokeServerUnavailableError: [errors.ServerError],
            InvokeBadRequestError: [
                errors.ClientError,
                errors.UnknownFunctionCallArgumentError,
                errors.UnsupportedFunctionError,
                errors.FunctionInvocationError,
            ],
        }

    @staticmethod
    def _calculate_tokens_from_usage_metadata(
        usage_metadata: types.GenerateContentResponseUsageMetadata | None,
    ) -> tuple[int, int]:
        """
        Calculate prompt and completion tokens from usage metadata.

        :param usage_metadata: Usage metadata from Gemini response
        :return: Tuple of (prompt_tokens, completion_tokens)
        """
        if not usage_metadata:
            return 0, 0

        # The pricing of tokens varies depending on the input modality.
        prompt_tokens_standard = 0

        # [ Pricing ]
        # https://ai.google.dev/gemini-api/docs/pricing?hl=zh-cn#gemini-2.5-pro
        # FIXME: Currently, Dify's pricing model cannot cover the tokens of multimodal resources
        # FIXME: Unable to track caching, Grounding, Live API
        if usage_metadata.prompt_tokens_details:
            for _mtc in usage_metadata.prompt_tokens_details:
                if _mtc.modality in [
                    types.MediaModality.TEXT,
                    types.MediaModality.IMAGE,
                    types.MediaModality.VIDEO,
                    types.MediaModality.MODALITY_UNSPECIFIED,
                    types.MediaModality.AUDIO,
                    types.MediaModality.DOCUMENT,
                ]:
                    prompt_tokens_standard += _mtc.token_count

        # Number of tokens present in thoughts output.
        thoughts_token_count = usage_metadata.thoughts_token_count or 0
        # Number of tokens in the response(s).
        candidates_token_count = usage_metadata.candidates_token_count or 0
        # The reasoning content and final answer of the Gemini model are priced using the same standard.
        completion_tokens = thoughts_token_count + candidates_token_count
        # The `prompt_tokens` includes the historical conversation QA plus the current input.
        prompt_tokens = prompt_tokens_standard

        return prompt_tokens, completion_tokens

    @staticmethod
    def _set_chat_parameters(
        *,
        config: types.GenerateContentConfig,
        model_parameters: Mapping[str, Any],
        stop: List[str] | None = None,
    ) -> None:
        if schema := model_parameters.get("json_schema"):
            try:
                schema = json.loads(schema)
            except (TypeError, ValueError) as exc:
                raise InvokeError("Invalid JSON Schema") from exc
            config.response_json_schema = schema
            config.response_mime_type = "application/json"

        if stop:
            config.stop_sequences = stop

        config.top_p = model_parameters.get("top_p", None)
        config.top_k = model_parameters.get("top_k", None)
        config.temperature = model_parameters.get("temperature", None)
        config.max_output_tokens = model_parameters.get("max_output_tokens", None)

        if media_resolution := model_parameters.get("media_resolution", ""):
            if media_resolution in ["Default"]:
                config.media_resolution = types.MediaResolution.MEDIA_RESOLUTION_UNSPECIFIED
            elif media_resolution in ["Low"]:
                config.media_resolution = types.MediaResolution.MEDIA_RESOLUTION_LOW
            elif media_resolution in ["Medium"]:
                config.media_resolution = types.MediaResolution.MEDIA_RESOLUTION_MEDIUM
            elif media_resolution in ["High"]:
                config.media_resolution = types.MediaResolution.MEDIA_RESOLUTION_HIGH

    @staticmethod
    def _set_service_tier(
        *, config: types.GenerateContentConfig, model_parameters: Mapping[str, Any]
    ) -> None:
        service_tier = model_parameters.get("service_tier")
        if service_tier is None:
            return

        if isinstance(service_tier, str):
            tier_map = {
                "standard": types.ServiceTier.STANDARD,
                "flex": types.ServiceTier.FLEX,
                "priority": types.ServiceTier.PRIORITY,
            }
            service_tier = tier_map.get(
                service_tier.lower(), types.ServiceTier.UNSPECIFIED
            )
        if isinstance(service_tier, types.ServiceTier):
            config.service_tier = service_tier

    @staticmethod
    def _apply_service_tier_pricing(
        usage: LLMUsage,
        response: types.GenerateContentResponse,
        requested_service_tier: types.ServiceTier | str | None = None,
    ) -> LLMUsage:
        headers = getattr(getattr(response, "sdk_http_response", None), "headers", None)
        actual_service_tier = (
            next(
                (
                    str(value).lower()
                    for name, value in headers.items()
                    if name.lower() == "x-gemini-service-tier"
                ),
                None,
            )
            if isinstance(headers, Mapping)
            else None
        )
        requested = (
            requested_service_tier.value
            if isinstance(requested_service_tier, types.ServiceTier)
            else requested_service_tier
        )
        multiplier = _SERVICE_TIER_PRICE_MULTIPLIERS.get(
            actual_service_tier or str(requested or "standard").lower()
        )
        if multiplier is None:
            return usage

        usage.prompt_unit_price *= multiplier
        usage.prompt_price *= multiplier
        usage.completion_unit_price *= multiplier
        usage.completion_price *= multiplier
        usage.total_price = usage.prompt_price + usage.completion_price
        return usage

    @staticmethod
    def _set_image_config(
            *, config: types.GenerateContentConfig, model_parameters: Mapping[str, Any], model: str
    ):
        if model not in IMAGE_GENERATION_MODELS:
            return

        aspect_ratio = model_parameters.get("aspect_ratio")
        if not isinstance(aspect_ratio, str) or aspect_ratio not in [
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
            # Only the Gemini 3.1 Flash Image models accept these; the others
            # reject them upstream with an explicit 400.
            "4:1",
            "8:1",
        ]:
            aspect_ratio = None

        resolution = model_parameters.get("resolution")
        if not isinstance(resolution, str) or resolution not in ["1K", "2K", "4K"]:
            resolution = None

        config.image_config = types.ImageConfig(image_size=resolution, aspect_ratio=aspect_ratio)

    @staticmethod
    def _set_thinking_config(
        *, config: types.GenerateContentConfig, model_parameters: Mapping[str, Any], model_name: str
    ) -> None:
        # FIXME: 2025-08-21
        # This blacklist is a temporary workaround. A more robust solution is needed
        # to handle how `thinking_config` is applied to different models.
        #
        # The final solution should:
        # 1. Clearly define which models are incompatible with dynamic `thinking_config` changes,
        #    improving on the current prefix-based blacklist.
        # 2. Prevent errors for upcoming mixed-mode models (e.g., `nano-banana`) when
        #    `thinking_config` is set.
        # 3. Gracefully handle models that either don't support thinking mode switching
        #    (e.g., `gemini-2.5-pro`) or lack thinking mode entirely (e.g., `gemini-2.0-flash`),
        #    instead of causing an immediate error.
        blacklist_thinking_prefix = IMAGE_GENERATION_MODELS
        for _prefix in blacklist_thinking_prefix:
            if model_name.startswith(_prefix):
                return

        include_thoughts = model_parameters.get("include_thoughts", None)
        thinking_budget = model_parameters.get("thinking_budget", None)
        thinking_mode = model_parameters.get("thinking_mode", None)
        thinking_level = model_parameters.get("thinking_level", None)

        # Must be explicitly handled here, where the three states True, False, and None each have specific meanings.
        if thinking_mode is None:
            if isinstance(thinking_budget, int) and thinking_budget == 0:
                thinking_budget = -1
        elif thinking_mode is False:
            thinking_budget = 0
        elif thinking_mode:
            if (isinstance(thinking_budget, int) and thinking_budget == 0) or (
                thinking_budget is None
            ):
                thinking_budget = -1

        if isinstance(thinking_level, str):
            level_map = {
                "minimal": types.ThinkingLevel.MINIMAL,
                "low": types.ThinkingLevel.LOW,
                "medium": types.ThinkingLevel.MEDIUM,
                "high": types.ThinkingLevel.HIGH,
                "xhigh": types.ThinkingLevel.XHIGH,
            }
            thinking_level = level_map.get(
                thinking_level.lower(), types.ThinkingLevel.THINKING_LEVEL_UNSPECIFIED
            )
        if not isinstance(thinking_level, types.ThinkingLevel):
            thinking_level = None

        config.thinking_config = types.ThinkingConfig(
            include_thoughts=include_thoughts,
            thinking_budget=thinking_budget,
            thinking_level=thinking_level,
        )

    @staticmethod
    def _set_response_modalities(*, config: types.GenerateContentConfig, model_name: str) -> None:
        if model_name in IMAGE_GENERATION_MODELS:
            config.response_modalities = [types.Modality.TEXT.value, types.Modality.IMAGE.value]
        elif model_name in [
            "models/gemini-2.5-flash-preview-native-audio-dialog",
            "models/gemini-2.5-flash-exp-native-audio-thinking-dialog",
            "models/gemini-2.5-flash-live-preview",
            "models/gemini-2.0-flash-live-001",
        ]:
            config.response_modalities = [types.Modality.AUDIO.value]

    @staticmethod
    def _validate_feature_compatibility(
        model_parameters: Mapping[str, Any], tools: Optional[list[PromptMessageTool]] = None
    ) -> dict[str, Any]:
        """
        Validate that the requested features are compatible with each other.

        Feature compatibility rules:
        1. Structured output (json_schema) is exclusive - cannot be used with any other feature
        2. url_context and grounding can be used together
        3. url_context and code_execution cannot be used together
        4. grounding and code_execution can be used together
        5. When custom tools (function calling) are provided, automatically disable
           tool-use features (grounding, url_context, code_execution) to avoid conflicts

        :param model_parameters: Model parameters containing feature flags
        :param tools: Custom tools defined by the user
        :return: Adjusted model parameters dictionary
        :raises InvokeError: If incompatible features are enabled
        """
        # Create a mutable copy of model_parameters
        adjusted_params = dict(model_parameters)

        # Rule 5: When custom tools are provided, disable tool-use features
        # to prevent "Tool use with function calling is unsupported" error
        if tools:
            if adjusted_params.get("grounding"):
                logging.debug("Disabling grounding due to custom tools presence")
                adjusted_params["grounding"] = False
            if adjusted_params.get("url_context"):
                logging.debug("Disabling url_context due to custom tools presence")
                adjusted_params["url_context"] = False
            if adjusted_params.get("code_execution"):
                logging.debug("Disabling code_execution due to custom tools presence")
                adjusted_params["code_execution"] = False

        # Extract feature flags for validation
        features = {
            "json_schema": bool(adjusted_params.get("json_schema")),
            "grounding": bool(adjusted_params.get("grounding")),
            "url_context": bool(adjusted_params.get("url_context")),
            "code_execution": bool(adjusted_params.get("code_execution")),
            "tools": bool(tools),
        }

        # Get list of enabled features for logging
        enabled_features = [name for name, enabled in features.items() if enabled]

        # Early return if no features are enabled
        if not enabled_features:
            return adjusted_params

        # Rule 1: json_schema is mutually exclusive with all other features
        if features["json_schema"] and len(enabled_features) > 1:
            other_features = [f for f in enabled_features if f != "json_schema"]
            raise InvokeError(
                f"Structured output (json_schema) cannot be used with: {', '.join(other_features)}"
            )

        # Rule 3: url_context and code_execution cannot be used together
        if features["url_context"] and features["code_execution"]:
            raise InvokeError("`url_context` and `code_execution` cannot be enabled simultaneously")

        # Log enabled features for debugging
        if enabled_features:
            logging.debug(f"Enabled Gemini features: {', '.join(enabled_features)}")

        return adjusted_params

    def _set_tool_calling(
        self,
        *,
        config: types.GenerateContentConfig,
        model_parameters: Mapping[str, Any],
        tools: List[PromptMessageTool] | None = None,
    ) -> None:
        config.tools = []

        if model_parameters.get("grounding"):
            config.tools.append(types.Tool(google_search=types.GoogleSearch()))

        if model_parameters.get("url_context"):
            config.tools.append(types.Tool(url_context=types.UrlContext()))

        if model_parameters.get("code_execution"):
            config.tools.append(types.Tool(code_execution=types.ToolCodeExecution()))

        if tools:
            config.tools.append(self._convert_tools_to_gemini_tool(tools))

    def _build_gemini_contents(
        self,
        prompt_messages: list[PromptMessage],
        genai_client: genai.Client,
        config: types.GenerateContentConfig,
        file_server_url_prefix: str | None = None,
        model_parameters: Mapping[str, Any] | None = None,
    ) -> List[types.Content]:
        """
        Build Gemini contents from prompt messages with proper role alternation

        :param prompt_messages: list of prompt messages
        :param genai_client: Google GenAI client
        :param config: GenerateContentConfig object
        :param file_server_url_prefix: optional file server URL prefix
        :param model_parameters: model parameters dictionary
        :return: list of Gemini Content objects ready for use
        """
        contents = []

        for msg in prompt_messages:
            content = self._format_message_to_gemini_content(
                msg, genai_client, config, file_server_url_prefix, model_parameters
            )

            if not content:
                continue

            # Merge consecutive messages with same role for proper alternation
            if contents and contents[-1].role == content.role:
                contents[-1].parts.extend(content.parts)
            else:
                contents.append(content)
        return contents

    def _format_message_to_gemini_content(
        self,
        message: PromptMessage,
        genai_client: genai.Client,
        config: types.GenerateContentConfig,
        file_server_url_prefix: str | None = None,
        model_parameters: Mapping[str, Any] | None = None,
    ) -> types.Content | None:
        """
        Format a single message into Contents for Google GenAI SDK

        :param message: one PromptMessage
        :param genai_client: Google GenAI client
        :param config: GenerateContentConfig object
        :param file_server_url_prefix: optional file server URL prefix
        :param model_parameters: model parameters dictionary
        :return: Gemini Content representation of message
        """

        def _build_text_parts(_content: str | TextPromptMessageContent, *, is_assistant_tree: bool = False) -> List[types.Part]:
            text_parts = []
            if isinstance(_content, TextPromptMessageContent):
                _content = _content.data
            if message.role == PromptMessageRole.ASSISTANT:
                _content = re.sub(r"^<think>.*?</think>\s*", "", _content, count=1, flags=re.DOTALL)
            if _content:
                _unverified_part = types.Part.from_text(text=_content)
                if is_assistant_tree:
                    _unverified_part.thought_signature = DEFAULT_THOUGHT_SIGNATURE
                text_parts.append(_unverified_part)
            return text_parts

        # Helper function to build parts from content
        def build_parts(content: str | List[PromptMessageContentUnionTypes], *, is_assistant_tree: bool = False) -> List[types.Part]:
            if isinstance(content, str):
                return _build_text_parts(content, is_assistant_tree=is_assistant_tree)

            parts_ = []
            for obj in content:
                if obj.type == PromptMessageContentType.TEXT:
                    parts_.extend(_build_text_parts(obj, is_assistant_tree=is_assistant_tree))
                else:
                    # Filter files based on type and supported formats
                    should_upload = True

                    if obj.type == PromptMessageContentType.DOCUMENT:
                        # For documents: use blacklist (skip unsupported types)
                        if obj.mime_type in UNSUPPORTED_DOCUMENT_TYPES:
                            should_upload = False
                        # Additional check by file extension
                        if obj.format and obj.format.lower() in UNSUPPORTED_EXTENSIONS:
                            should_upload = False

                    # Upload only if the file type is supported
                    if should_upload:
                        # The aihubmix proxy does not support the Google Files API, so inline file mode is used by default.
                        # Inline mode embeds file data directly in the request, without uploading to Google.
                        use_inline_file = (model_parameters or {}).get("use_inline_file", True)

                        if use_inline_file:
                            # Use inline mode: embed file data directly in the request
                            file_data, mime_type = self._get_file_data(obj, file_server_url_prefix)
                            _unverified_part = types.Part.from_bytes(
                                data=file_data, mime_type=mime_type
                            )
                            if is_assistant_tree:
                                _unverified_part.thought_signature = DEFAULT_THOUGHT_SIGNATURE
                            parts_.append(_unverified_part)
                        else:
                            # Use Files API mode: upload the file to Google and reference it using a URI
                            uri, mime_type = self._upload_file_content_to_google(
                                obj, genai_client, file_server_url_prefix
                            )
                            _unverified_part = types.Part.from_uri(file_uri=uri, mime_type=mime_type)
                            if is_assistant_tree:
                                _unverified_part.thought_signature = DEFAULT_THOUGHT_SIGNATURE
                            parts_.append(_unverified_part)
                    else:
                        # Log skipped files for debugging
                        logging.debug(
                            f"Skipping unsupported file: type={obj.type}, "
                            f"mime_type={obj.mime_type}, format={obj.format}"
                        )
            return parts_

        # Process different message types
        if isinstance(message, UserPromptMessage):
            return types.Content(role="user", parts=build_parts(message.content))

        elif isinstance(message, AssistantPromptMessage):
            parts = []

            # Handle text content (remove thinking tags)
            if message.content:
                parts.extend(build_parts(message.content, is_assistant_tree=True))

            # Handle tool calls
            # https://ai.google.dev/gemini-api/docs/function-calling?hl=zh-cn&example=chart#how-it-works
            if message.tool_calls:
                for call in message.tool_calls:
                    parts.append(
                        types.Part(
                            function_call=types.FunctionCall(
                                id=call.id,
                                name=call.function.name,
                                args=json.loads(call.function.arguments),
                            ),
                            thought_signature=DEFAULT_THOUGHT_SIGNATURE,
                        )
                    )

            # Filter out assistant messages with empty parts to avoid invalid requests
            if not parts:
                return None

            return types.Content(role="model", parts=parts)

        elif isinstance(message, SystemPromptMessage):
            # String content -> system instruction
            if isinstance(message.content, str):
                config.system_instruction = message.content
                return None

            # List content -> convert to user message (Files[] compatibility)
            if isinstance(message.content, list):
                return types.Content(role="user", parts=build_parts(message.content))

        elif isinstance(message, ToolPromptMessage):
            return types.Content(
                # The role `function` does not exist.
                # https://googleapis.github.io/python-genai/genai.html#genai.types.Content.role
                role="user",
                parts=[
                    types.Part(
                        function_response=types.FunctionResponse(
                            id=message.tool_call_id,
                            name=message.name,
                            response={"response": message.content},
                        )
                    )
                ],
            )

        else:
            raise ValueError(f"Unknown message type: {type(message).__name__}")

    def _handle_generate_response(
        self,
        model: str,
        credentials: dict,
        response: types.GenerateContentResponse,
        prompt_messages: list[PromptMessage],
        requested_service_tier: types.ServiceTier | str | None = None,
    ) -> LLMResult:
        """
        Handle llm response

        :param model: model name
        :param credentials: credentials
        :param response: response
        :param prompt_messages: prompt messages
        :return: llm response
        """
        # transform assistant message to prompt message
        # Always use _parse_parts to ensure consistent response format (list of PromptMessageContent)
        # This fixes the "'str' object has no attribute 'get'" error that occurs when
        # downstream code expects structured content but receives a plain string
        parts = response.candidates[0].content.parts if response.candidates[0].content else []
        assistant_prompt_message = self._parse_parts(parts)

        # calculate num tokens
        prompt_tokens, completion_tokens = self._calculate_tokens_from_usage_metadata(
            response.usage_metadata
        )

        # Fallback to manual calculation if tokens are not available
        if prompt_tokens == 0 or completion_tokens == 0:
            prompt_tokens = self.get_num_tokens(model, credentials, prompt_messages)
            completion_tokens = self.get_num_tokens(model, credentials, [assistant_prompt_message])

        # transform usage
        # copy credentials to avoid modifying the original dict
        usage = self._calc_response_usage(
            model=model,
            credentials=dict(credentials),
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
        )
        usage = self._apply_service_tier_pricing(
            usage, response, requested_service_tier
        )

        # transform response
        return LLMResult(
            model=model,
            prompt_messages=prompt_messages,
            message=assistant_prompt_message,
            usage=usage,
        )

    def _handle_generate_stream_response(
        self,
        model: str,
        credentials: dict,
        response: Iterator[types.GenerateContentResponse],
        prompt_messages: list[PromptMessage],
        genai_client: genai.Client,
        requested_service_tier: types.ServiceTier | str | None = None,
    ) -> Generator[LLMResultChunk]:
        """
        Handle llm stream response

        # -- Usage Sample -- #
        chunk.usage_metadata=GenerateContentResponseUsageMetadata(
          candidates_token_count=58,
          prompt_token_count=24,
          prompt_tokens_details=[
            ModalityTokenCount(
              modality=<MediaModality.TEXT: 'TEXT'>,
              token_count=24
            ),
          ],
          thoughts_token_count=862,
          total_token_count=944
        )

        :param model: model name
        :param credentials: credentials
        :param response: response
        :param prompt_messages: prompt messages
        :param genai_client: genai client to keep alive during streaming
        :return: llm response chunk generator result
        """
        # Keep a reference to the client to prevent it from being garbage collected
        # while the generator is still active.
        _genai_client = genai_client

        index = -1
        self.is_thinking = False

        for chunk in response:
            if (
                not chunk.candidates
                or not chunk.candidates[0].content
                or (not chunk.candidates[0].content.parts and not chunk.candidates[0].finish_reason)
            ):
                continue
            candidate = chunk.candidates[0]
            parts = candidate.content.parts if candidate.content else []
            message = self._parse_parts(parts)

            index += len(parts) if parts else 0

            # if the stream is not finished, yield the chunk
            if not candidate.finish_reason:
                yield LLMResultChunk(
                    model=model,
                    prompt_messages=list(prompt_messages),
                    delta=LLMResultChunkDelta(index=index, message=message),
                )
            # if the stream is finished, yield the chunk and the finish reason
            else:
                # If we're still in thinking mode at the end, close it
                if self.is_thinking:
                    message.content.append(TextPromptMessageContent(data="\n\n</think>"))

                prompt_tokens, completion_tokens = self._calculate_tokens_from_usage_metadata(
                    chunk.usage_metadata
                )

                # Fallback to manual calculation if tokens are not available
                if prompt_tokens == 0 or completion_tokens == 0:
                    prompt_tokens = self.get_num_tokens(
                        model=model, credentials=credentials, prompt_messages=prompt_messages
                    )
                    completion_tokens = self.get_num_tokens(
                        model=model, credentials=credentials, prompt_messages=[message]
                    )
                usage = self._calc_response_usage(
                    model=model,
                    credentials=dict(credentials),
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                )
                usage = self._apply_service_tier_pricing(
                    usage, chunk, requested_service_tier
                )
                yield LLMResultChunk(
                    model=model,
                    prompt_messages=list(prompt_messages),
                    delta=LLMResultChunkDelta(
                        index=index,
                        message=message,
                        finish_reason=candidate.finish_reason,
                        usage=usage,
                    ),
                )

    def _parse_parts(self, parts: Sequence[types.Part] | None, /) -> AssistantPromptMessage:
        """

        Args:
            parts: [
            {
              "video_metadata": null,
              "thought": null,
              "inline_data": null,
              "file_data": null,
              "thought_signature": null,
              "code_execution_result": null,
              "executable_code": null,
              "function_call": null,
              "function_response": null,
              "text": "<|CHUNK|>"
            }
          ]

        Returns:

        """
        contents: list[PromptMessageContent] = []
        function_calls = []
        
        if not parts:
            return AssistantPromptMessage(
                content=contents,
                tool_calls=function_calls,  # type: ignore
            )
            
        for part in parts:
            if part.text:
                # Check if we need to start thinking mode
                if part.thought is True and not self.is_thinking:
                    contents.append(TextPromptMessageContent(data="<think>\n\n"))
                    self.is_thinking = True

                # Check if we need to end thinking mode
                elif part.thought is None and self.is_thinking:
                    contents.append(TextPromptMessageContent(data="\n\n</think>"))
                    self.is_thinking = False

                contents.append(TextPromptMessageContent(data=part.text))

            # TODO:
            #  Upstream needs to provide a new type of PromptMessageContent for tracking the code executor's behavior.
            #  executable_code and code_execution_result should not be used as user messages from protocol implementation standards
            if part.executable_code:
                with suppress(Exception):
                    code = part.executable_code.code
                    language = part.executable_code.language.lower()
                    code_block = f"\n```{language}\n{code}\n```\n"
                    contents.append(TextPromptMessageContent(data=code_block))
            if part.code_execution_result:
                with suppress(Exception):
                    result_tpl = f"\n```\n{part.code_execution_result.output}\n```\n"
                    contents.append(TextPromptMessageContent(data=result_tpl))

            # A predicted [FunctionCall] returned from the model that contains a string
            # representing the [FunctionDeclaration.name] with the parameters and their values.
            if part.function_call:
                function_call_part: types.FunctionCall = part.function_call
                function_call_id = function_call_part.id
                if not function_call_id:
                    function_call_id = f"gemini_call_{function_call_part.name}_{time.time_ns()}"
                    logging.info(f"Generated function call ID: {function_call_id}")
                function_call_name = function_call_part.name
                function_call_args = function_call_part.args
                if not isinstance(function_call_name, str):
                    raise InvokeError("function_call_name received is not a string")
                if not isinstance(function_call_args, dict):
                    raise InvokeError("function_call_args received is not a dict")
                tool_call = AssistantPromptMessage.ToolCall(
                    id=function_call_id,
                    type="function",
                    function=AssistantPromptMessage.ToolCall.ToolCallFunction(
                        name=function_call_name, arguments=json.dumps(function_call_args)
                    ),
                )
                function_calls.append(tool_call)

            # Inlined bytes data
            if part.inline_data:
                inline_data = part.inline_data
                mime_type = inline_data.mime_type
                data = inline_data.data
                if mime_type is None:
                    raise InvokeError("receive inline_data with no mime_type")
                if data is None:
                    raise InvokeError("receive inline_data with no data")
                if mime_type.startswith("image/"):
                    mime_subtype = mime_type.split("/", maxsplit=1)[-1]
                    base64_data = base64.b64encode(data).decode()
                    
                    # Here the data returned by genai-sdk is already a base64-encoded
                    # byte string, so just decode it to utf-8 string is enough.
                    contents.append(
                        ImagePromptMessageContent(
                            format=mime_subtype,
                            base64_data=base64_data,
                            mime_type=mime_type,
                            detail=ImagePromptMessageContent.DETAIL.HIGH,
                        )
                    )
                else:
                    raise InvokeError(f"unsupported mime_type {mime_type}")

        # FIXME: This is a workaround to fix the typing issue in the dify_plugin
        # https://github.com/langgenius/dify-plugin-sdks/issues/41
        # fixed_contents = [content.model_dump(mode="json") for content in contents]
        message = AssistantPromptMessage(
            content=contents, tool_calls=function_calls  # type: ignore
        )
        return message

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
    ) -> Union[LLMResult, Generator[LLMResultChunk]]:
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
        _ = user
        return self._generate(
            model, credentials, prompt_messages, model_parameters, tools, stop, stream, user
        )

    def _generate(
        self,
        model: str,
        credentials: dict,
        prompt_messages: list[PromptMessage],
        model_parameters: Mapping[str, Any],
        tools: Optional[list[PromptMessageTool]] = None,
        stop: Optional[list[str]] = None,
        stream: bool = True,
        user: Optional[str] = None,
    ) -> Union[LLMResult, Generator[LLMResultChunk]]:

        # Validate and adjust feature compatibility
        model_parameters = self._validate_feature_compatibility(model_parameters, tools)
        if model in NO_SAMPLING_OR_PREFILL_MODELS:
            for parameter in ("temperature", "top_p", "top_k"):
                model_parameters.pop(parameter, None)

        # == InitConfig == #

        config = types.GenerateContentConfig()
        api_url = ((credentials.get("api_url_custom") if credentials.get("api_url") == "__custom__" else credentials.get("api_url")) or "https://aihubmix.com").rstrip("/")
        genai_client = genai.Client(api_key=credentials["api_key"], http_options={
            "base_url": f"{api_url}/gemini",
            "api_version": GEMINI_API_VERSION,
            "headers": {
                "APP-Code": "Dify2025"
            }
        })

        # == ChatConfig == #

        self._set_chat_parameters(config=config, model_parameters=model_parameters, stop=stop)
        self._set_service_tier(config=config, model_parameters=model_parameters)

        # Build contents from prompt messages
        file_server_url_prefix = credentials.get("file_url") or None
        contents = self._build_gemini_contents(
            prompt_messages=prompt_messages,
            genai_client=genai_client,
            config=config,
            file_server_url_prefix=file_server_url_prefix,
            model_parameters=model_parameters,
        )

        if model in NO_SAMPLING_OR_PREFILL_MODELS:
            last_nonempty_content = next(
                (content for content in reversed(contents) if content.parts), None
            )
            if not last_nonempty_content or last_nonempty_content.role == "model":
                raise InvokeBadRequestError(
                    f"{model} requires a non-empty final user turn"
                )

        # == ImageConfig == #

        self._set_image_config(config=config, model_parameters=model_parameters, model=model)

        # == ThinkingConfig == #

        # To reduce ambiguity, when both configurable parameters are not specified,
        # this configuration should not be explicitly declared.

        # For models that do not support the reasoning mode (such as gemini-2.0-flash),
        # incorrectly setting include_thoughts to True will not cause a system error.

        # When include_thoughts is True, thinking_budget must not be None to obtain valid thinking content.

        # However, setting thinking_budget for models that do not support the thinking mode
        # will result in a 400 INVALID_ARGUMENT error.

        self._set_thinking_config(
            config=config, model_parameters=model_parameters, model_name=model
        )

        # == ResponseModalitiesConfig == #

        # The Gemini part of the model can output mixed-modal responses,
        # e.g. generate images, generate audio.

        self._set_response_modalities(config=config, model_name=model)

        # == ToolUseConfig == #

        # Must be executed after `_validate_feature_compatibility`
        self._set_tool_calling(config=config, model_parameters=model_parameters, tools=tools)

        # == InvokeModel == #

        if stream:
            response = genai_client.models.generate_content_stream(
                model=model, contents=contents, config=config
            )
            return self._handle_generate_stream_response(
                model,
                credentials,
                response,
                prompt_messages,
                genai_client,
                config.service_tier,
            )

        response = genai_client.models.generate_content(
            model=model, contents=contents, config=config
        )
        return self._handle_generate_response(
            model, credentials, response, prompt_messages, config.service_tier
        )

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
        :return:md = genai.GenerativeModel(model)
        """
        prompt = self._convert_messages_to_prompt(prompt_messages)

        # TODO(QIN2DIM): Fix the issue of inaccurate counting of Gemini Tokens
        return self._get_num_tokens_by_gpt2(prompt)

    def validate_credentials(self, model: str, credentials: dict) -> None:
        """
        Validate model credentials

        :param model: model name
        :param credentials: model credentials
        :return:
        """
        try:
            genai_client = genai.Client(
                api_key=credentials["google_api_key"],
                http_options=types.HttpOptions(
                    base_url=credentials.get("google_base_url", None),
                    api_version=GEMINI_API_VERSION,
                ),
            )
            genai_client.models.count_tokens(model=model, contents="ping")
        except Exception as ex:
            raise CredentialsValidateFailedError(str(ex))
