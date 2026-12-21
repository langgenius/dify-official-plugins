import base64
import json
import logging
import re
import time
from collections.abc import Generator, Iterator, Sequence
from contextlib import suppress
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any, List, Mapping, Optional, Union

from dify_plugin.entities.model import AIModelEntity
from dify_plugin.entities.model.llm import (
    LLMResult,
    LLMResultChunk,
    LLMResultChunkDelta,
    LLMUsage,
)
from dify_plugin.entities.model.message import (
    AssistantPromptMessage,
    ImagePromptMessageContent,
    PromptMessage,
    PromptMessageContent,
    PromptMessageContentType,
    PromptMessageContentUnionTypes,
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
    InvokeError,
    InvokeRateLimitError,
    InvokeServerUnavailableError,
)
from dify_plugin.interfaces.model.large_language_model import LargeLanguageModel
from google import genai
from google.genai import errors, types
from google.genai._gaos.lib.compat_errors import (
    APIStatusError as InteractionsAPIStatusError,
)

from ._strict_usage import (
    MISSING_USAGE_MESSAGE,
    StrictInteractions,
    StrictModels,
    generate_counts,
    interaction_counts,
    strict_actual_usage,
    with_terminal_usage,
)
from .file_parts import GeminiFileMode, GeminiFilePartFactory
from .model_schema import with_inline_file_parameter
from .utils import FileCache

file_cache = FileCache()

# Standard image output prices in USD per million tokens.
IMAGE_OUTPUT_RATES = {
    "gemini-nano-banana-3": 30,
    "gemini-nano-banana-2.1": 30,
    "gemini-3.1-flash-image": 60,
    "gemini-3.1-flash-lite-image": 30,
    "gemini-3-pro-image": 120,
}
FLASH_PROMO_MODELS = {
    "gemini-3.8-flash", "gemini-3.6-flash",
    # The API redirects these older IDs to 3.8 or 3.6.
    "gemini-3.7-flash", "gemini-3.5-flash", "gemini-2.5-pro",
}
IMAGE_MODELS_WITHOUT_THINKING_CONFIG = (
    "gemini-2.5-flash-image",
    "gemini-3-pro-image-preview",
)
IMAGE_GENERATION_MODELS = {*IMAGE_MODELS_WITHOUT_THINKING_CONFIG, *IMAGE_OUTPUT_RATES}
GEMINI_4_MODELS = {
    "gemini-4-argon",
    "gemini-4-carbon",
    "gemini-4-hydrogen",
    "gemini-4-neon",
}
FLASH_ALIASES = {"gemini-flash-latest", "gemini-flash-lite-latest"}
NO_SAMPLING_OR_PREFILL_MODELS = GEMINI_4_MODELS | FLASH_PROMO_MODELS | FLASH_ALIASES | {
    "gemini-2.5-flash",
    "gemini-3.5-flash-lite",
}

# https://ai.google.dev/gemini-api/docs/thought-signatures#faqs
DEFAULT_THOUGHT_SIGNATURE: bytes = b"skip_thought_signature_validator"
_DISABLE_SYSTEM_PROMOTION = "_disable_system_promotion"
_SERVICE_TIER_PRICE_MULTIPLIERS = {
    "flex": Decimal("0.5"),
    "priority": Decimal("1.8"),
}


def _interactions_media_block(mime_type: str) -> str | None:
    """Map a MIME type to an Interactions API media block type.

    Uses the exact MIME list the Interactions API documents for ``document``
    (``application/pdf`` and ``text/csv``, per the SDK's
    ``DocumentContentMimeType``) plus Microsoft Office/OpenDocument. Other
    ``text/*`` and ``application/json`` are sent as inline ``text``;
    image/audio/video use their own block types. MIME parameters (e.g.
    ``text/csv; charset=utf-8``) are stripped before matching. Returns ``None``
    for unrecognised MIME types — callers must fail rather than omit the
    payload.
    """
    mime = (mime_type or "").split(";", maxsplit=1)[0].strip().lower()
    if mime.startswith(("image/", "audio/", "video/")):
        return mime.split("/", maxsplit=1)[0]
    if mime in {
        "application/pdf",
        "text/csv",
        "application/msword",
        "application/vnd.ms-excel",
        "application/vnd.ms-powerpoint",
    } or mime.startswith(
        (
            "application/vnd.openxmlformats-officedocument.",
            "application/vnd.oasis.opendocument.",
        )
    ):
        return "document"
    if mime.startswith("text/") or mime == "application/json":
        return "text"
    return None


class GoogleLargeLanguageModel(LargeLanguageModel):
    is_thinking = None

    def predefined_models(self) -> list[AIModelEntity]:
        schemas = [
            with_inline_file_parameter(model) for model in super().predefined_models()
        ]
        # https://aistudio.google.com/docs/pricing#gemini-3.8-flash
        if datetime.now(UTC).date() >= date(2027, 1, 1):
            for schema in schemas:
                if schema.model in FLASH_PROMO_MODELS and schema.pricing:
                    schema.pricing.input = Decimal("1.50")
                    schema.pricing.output = Decimal("7.50")
        return schemas

    def _convert_messages_to_prompt(self, messages: list[PromptMessage]) -> str:
        """
        Format a list of messages into a full prompt for the Google model

        :param messages: List of PromptMessage to combine.
        :return: Combined string with necessary human_prompt and ai_prompt tags.
        """
        messages = messages.copy()
        text = "".join(
            (self._convert_one_message_to_text(message) for message in messages)
        )
        return text.rstrip()

    @staticmethod
    def _convert_tools_to_gemini_tool(tools: list[PromptMessageTool]) -> types.Tool:
        """
        Convert tool messages to google-genai's Tool Type.

        Since google-genai 2.34 the SDK supports native JSON Schema through
        ``FunctionDeclaration.parameters_json_schema`` (mutually exclusive with
        ``parameters``). Passing the Dify tool's JSON Schema object through
        preserves the original parameter types (integer/number/boolean/array/
        object, nested ``items``/``properties``, ``required``, unions, ``$ref``)
        instead of coercing every property to a string.

        :param tools: tool messages
        :return: Gemini tools
        """
        function_declarations = []
        for tool in tools:
            parameters = tool.parameters or {}
            # A schema that describes a bare object without properties is
            # rejected by the API; omit it entirely, as the previous
            # `parameters=None` path did.
            parameters_json_schema = (
                parameters if parameters.get("properties") else None
            )
            function_declarations.append(
                types.FunctionDeclaration(
                    name=tool.name,
                    # The REST API marks `description` as required.
                    description=tool.description or tool.name or "",
                    parameters_json_schema=parameters_json_schema,
                )
            )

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
            content = "".join(
                (c.data for c in content if c.type != PromptMessageContentType.IMAGE)
            )
        if isinstance(message, UserPromptMessage):
            message_text = f"{human_prompt} {content}"
        elif isinstance(message, AssistantPromptMessage):
            message_text = f"{ai_prompt} {content}"
            if message.tool_calls:
                message_text += "\n" + "\n".join(
                    f"{call.function.name} {call.function.arguments}"
                    for call in message.tool_calls
                )
        elif isinstance(message, SystemPromptMessage | ToolPromptMessage):
            message_text = f"{human_prompt} {content}"
        else:
            raise ValueError(f"Got unknown type {message}")
        return message_text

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
            InvokeBadRequestError: [
                errors.UnknownFunctionCallArgumentError,
                errors.UnsupportedFunctionError,
                errors.FunctionInvocationError,
            ],
        }

    def _transform_invoke_error(self, error: Exception) -> InvokeError:
        if isinstance(error, InvokeError):
            return error
        if isinstance(error, InteractionsAPIStatusError):
            error = errors.APIError(error.status_code, error.body)
        if not isinstance(error, errors.APIError):
            return super()._transform_invoke_error(error)

        # APIError.__str__ includes the entire response JSON, including details.
        message = (
            f"[gemini] {error.message or error.status or 'Gemini API request failed.'}"
        )
        if error.code == 429:
            return InvokeRateLimitError(message)
        if error.code in (401, 403):
            return InvokeAuthorizationError(message)
        if error.code >= 500:
            return InvokeServerUnavailableError(message)
        return InvokeBadRequestError(message)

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
        prompt_tokens = (
            usage_metadata.prompt_token_count or prompt_tokens_standard
        ) + (usage_metadata.tool_use_prompt_token_count or 0)

        return prompt_tokens, completion_tokens

    @staticmethod
    def _set_chat_parameters(
        *,
        config: types.GenerateContentConfig,
        model_parameters: Mapping[str, Any],
        stop: List[str] | None = None,
    ) -> None:
        if "json_schema" in model_parameters:
            config.response_mime_type = "application/json"
            if schema := model_parameters.get("json_schema"):
                try:
                    schema = json.loads(schema)
                except (TypeError, ValueError) as exc:
                    raise InvokeError("Invalid JSON Schema") from exc
                config.response_json_schema = schema

        if stop:
            config.stop_sequences = stop

        config.top_p = model_parameters.get("top_p", None)
        config.top_k = model_parameters.get("top_k", None)
        config.temperature = model_parameters.get("temperature", None)
        config.max_output_tokens = model_parameters.get("max_output_tokens", None)

        if media_resolution := model_parameters.get("media_resolution", ""):
            if media_resolution in ["Default"]:
                config.media_resolution = (
                    types.MediaResolution.MEDIA_RESOLUTION_UNSPECIFIED
                )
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
        # Backward compatibility with @Hanako's `flex_inference` changes
        if model_parameters.get("flex_inference", False):
            config.service_tier = types.ServiceTier.FLEX
            return

        service_tier = model_parameters.get("service_tier", None)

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
        response: Any,
        requested_service_tier: types.ServiceTier | str | None = None,
        model: str | None = None,
    ) -> LLMUsage:
        if model in GEMINI_4_MODELS:
            cached = (
                getattr(response.usage_metadata, "cached_content_token_count", None)
                or 0
            )
            if cached:
                usage.prompt_price -= (
                    cached
                    * usage.prompt_unit_price
                    * usage.prompt_price_unit
                    * Decimal("0.95")
                )
                usage.total_price = usage.prompt_price + usage.completion_price
        elif model in IMAGE_OUTPUT_RATES and response.usage_metadata:
            image_tokens = sum(
                part.token_count or 0
                for part in response.usage_metadata.candidates_tokens_details or []
                if part.modality == types.MediaModality.IMAGE
            )
            # The base output rate already covers all text and thinking tokens.
            usage.completion_price += (
                image_tokens
                * (Decimal(IMAGE_OUTPUT_RATES[model]) - usage.completion_unit_price)
                * usage.completion_price_unit
            )
            usage.total_price = usage.prompt_price + usage.completion_price
        actual_service_tier = getattr(response, "service_tier", None)
        if isinstance(actual_service_tier, types.ServiceTier):
            actual_service_tier = actual_service_tier.value
        if not isinstance(actual_service_tier, str):
            headers = getattr(
                getattr(response, "sdk_http_response", None), "headers", None
            )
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
        else:
            actual_service_tier = actual_service_tier.lower()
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
        *,
        config: types.GenerateContentConfig,
        model_parameters: Mapping[str, Any],
        model: str,
    ):
        if model not in IMAGE_GENERATION_MODELS:
            return

        # Nano Banana requests can fail when capped with maxOutputTokens.
        # https://aistudio.google.com/docs/image-generation#limitations
        config.max_output_tokens = None
        aspect_ratio = model_parameters.get("aspect_ratio")
        ratios = {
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
        }
        if model == "gemini-nano-banana-2.1":
            config.http_options = types.HttpOptions(api_version="v1")
        if model in {"gemini-nano-banana-2.1", "gemini-nano-banana-3", "gemini-3.1-flash-image"}:
            ratios.update({"1:4", "4:1", "1:8", "8:1"})
        if not isinstance(aspect_ratio, str) or aspect_ratio not in ratios:
            aspect_ratio = None

        resolution = model_parameters.get("resolution")
        sizes = {"1K", "2K", "4K"}
        if model == "gemini-nano-banana-3":
            sizes.add("8K")
        elif model == "gemini-3.1-flash-image":
            sizes.add("512")
        elif model == "gemini-3.1-flash-lite-image":
            sizes = set()  # Only the default 1K resolution is available.
        if not isinstance(resolution, str) or resolution not in sizes:
            resolution = None

        config.image_config = types.ImageConfig(
            image_size=resolution, aspect_ratio=aspect_ratio
        )

    @staticmethod
    def _set_thinking_config(
        *,
        config: types.GenerateContentConfig,
        model_parameters: Mapping[str, Any],
        model_name: str,
    ) -> None:
        if model_name.startswith(IMAGE_MODELS_WITHOUT_THINKING_CONFIG):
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
                "Minimal": types.ThinkingLevel.MINIMAL,
                "Low": types.ThinkingLevel.LOW,
                "Medium": types.ThinkingLevel.MEDIUM,
                "High": types.ThinkingLevel.HIGH,
            }
            if thinking_level == "Xhigh" and model_name in {
                "gemini-4-hydrogen",
                "gemini-4-neon",
            }:
                # The 2.x SDK predates XHIGH. Set the documented field on the wire.
                config.http_options = types.HttpOptions(
                    extra_body={
                        "generationConfig": {
                            "thinkingConfig": {"thinkingLevel": "XHIGH"}
                        }
                    }
                )
                thinking_level = None
            else:
                thinking_level = level_map.get(
                    thinking_level, types.ThinkingLevel.THINKING_LEVEL_UNSPECIFIED
                )
        if not isinstance(thinking_level, types.ThinkingLevel):
            thinking_level = None

        config.thinking_config = types.ThinkingConfig(
            include_thoughts=include_thoughts,
            thinking_budget=thinking_budget,
            thinking_level=thinking_level,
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
        elif model_name in [
            "models/gemini-2.5-flash-preview-native-audio-dialog",
            "models/gemini-2.5-flash-exp-native-audio-thinking-dialog",
            "models/gemini-2.5-flash-live-preview",
            "models/gemini-2.0-flash-live-001",
        ]:
            config.response_modalities = [types.Modality.AUDIO.value]

    @staticmethod
    def _is_gemini3(model: Optional[str]) -> bool:
        """Return True for Gemini 3 model names.

        Matches names like ``gemini-3-flash``, ``gemini-3.5-flash``,
        ``gemini-3-pro-preview``, and the bare ``gemini-3``. Does NOT
        match ``gemini-30-flash`` (no separator after ``gemini-3``),
        ``gemini-2.5-flash``, or non-Gemini families. Also handles
        the ``models/`` prefix and other provider path segments
        (e.g. ``publishers/google/models/gemini-3.5-flash`` — only
        the last segment after ``/`` is inspected).
        """
        if not model or not isinstance(model, str):
            return False
        m = model.strip().lower().split("/")[-1]
        if not m.startswith("gemini-3"):
            return False
        if len(m) == 8:  # bare "gemini-3"
            return True
        # require a separator right after "gemini-3" so we don't
        # accidentally match "gemini-30", "gemini-3abc", etc.
        return m[8] in frozenset({"-", ".", "/", "_"})

    @staticmethod
    def _validate_no_assistant_prefill(model: str, final_turn_type: str | None) -> None:
        if model not in NO_SAMPLING_OR_PREFILL_MODELS:
            return
        if final_turn_type is None or final_turn_type in {"model", "model_output"}:
            raise InvokeBadRequestError(f"{model} requires a non-empty final user turn")

    @staticmethod
    def _validate_feature_compatibility(
        model_parameters: Mapping[str, Any],
        tools: Optional[list[PromptMessageTool]] = None,
        model: Optional[str] = None,
    ) -> dict[str, Any]:
        """
        Validate that the requested features are compatible with each other.

        Feature compatibility rules:
        1. Structured output (json_schema) is exclusive on Gemini <= 2.5
           (the legacy ``generate_content`` endpoint rejects the combination
           with HTTP 400). Gemini 3 uses the Interactions API for this
           combination; Gemini 4 supports it through generateContent.
        2. url_context and grounding can be used together
        3. url_context and code_execution cannot be used together
        4. grounding and code_execution can be used together
        5. Gemini 4 supports native tools and custom functions in the same request.
           Older model configurations disable native tools when using custom functions.

        :param model_parameters: Model parameters containing feature flags
        :param tools: Custom tools defined by the user
        :param model: Target model name; used to detect Gemini 3+ for Rule 1 relaxation
        :return: Adjusted model parameters dictionary
        :raises InvokeError: If incompatible features are enabled
        """
        # Create a mutable copy of model_parameters
        adjusted_params = dict(model_parameters)

        if tools and model not in GEMINI_4_MODELS:
            for feature in ("grounding", "url_context", "code_execution"):
                if adjusted_params.get(feature):
                    logging.debug("Disabling %s due to custom tools presence", feature)
                    adjusted_params[feature] = False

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

        # Gemini 4 uses generateContent so SDK continuation also works with tools.
        if features["json_schema"] and len(enabled_features) > 1:
            if model in GEMINI_4_MODELS or GoogleLargeLanguageModel._is_gemini3(model):
                logging.debug("Allowing structured output with tools for %s", model)
            else:
                other_features = [f for f in enabled_features if f != "json_schema"]
                raise InvokeError(
                    f"Structured output (json_schema) cannot be used with: {', '.join(other_features)}"
                )

        # Rule 3: url_context and code_execution cannot be used together
        if features["url_context"] and features["code_execution"]:
            raise InvokeError(
                "`url_context` and `code_execution` cannot be enabled simultaneously"
            )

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
            if config.tools:
                config.tool_config = types.ToolConfig(
                    include_server_side_tool_invocations=True
                )
            config.tools.append(self._convert_tools_to_gemini_tool(tools))

    def _build_gemini_contents(
        self,
        prompt_messages: list[PromptMessage],
        genai_client: genai.Client,
        config: types.GenerateContentConfig,
        file_server_url_prefix: str | None = None,
        model_parameters: Mapping[str, Any] | None = None,
        api_key: str | None = None,
    ) -> List[types.Content]:
        """
        Build Gemini contents from prompt messages with proper role alternation

        :param prompt_messages: list of prompt messages
        :param genai_client: Google GenAI client
        :param config: GenerateContentConfig object
        :param file_server_url_prefix: optional file server URL prefix
        :param model_parameters: model parameters dictionary
        :param api_key: API key used to isolate the file cache per credential
        :return: list of Gemini Content objects ready for use
        """
        message_contents = []
        system_parts = []
        scalar_system_part_indexes = []
        last_system_string = None
        has_text_system_parts = False
        has_structured_system_fallback = False
        file_part_factory = GeminiFilePartFactory(
            genai_client=genai_client,
            file_server_url_prefix=file_server_url_prefix,
            cache=file_cache,
            mode=GeminiFileMode.from_parameters(model_parameters),
            api_key=api_key,
        )

        local_call_ids = set()
        for msg in prompt_messages:
            if isinstance(msg, SystemPromptMessage):
                if isinstance(msg.content, str):
                    last_system_string = msg.content
                    if msg.content:
                        scalar_system_part_indexes.append(len(system_parts))
                        system_parts.append(types.Part.from_text(text=msg.content))
                    continue

                if (
                    isinstance(msg.content, list)
                    and msg.content
                    and all(
                        isinstance(part, TextPromptMessageContent) and part.data
                        for part in msg.content
                    )
                ):
                    has_text_system_parts = True
                    parts = [
                        types.Part.from_text(text=part.data) for part in msg.content
                    ]
                    system_parts.extend(parts)
                    message_contents.append(
                        (types.Content(role="user", parts=parts), True, False)
                    )
                    continue

                if isinstance(msg.content, list):
                    has_structured_system_fallback = True

            content = self._format_message_to_gemini_content(
                msg,
                genai_client,
                config,
                file_server_url_prefix,
                model_parameters,
                file_part_factory,
                api_key,
            )
            if not content:
                continue
            if isinstance(msg, AssistantPromptMessage) and msg.tool_calls:
                native_calls = [
                    part.function_call
                    for part in content.parts or []
                    if part.function_call
                ]
                local_call_ids.update(
                    call.id
                    for call, native in zip(msg.tool_calls, native_calls)
                    if not native.id
                )
            elif (
                isinstance(msg, ToolPromptMessage)
                and msg.tool_call_id in local_call_ids
            ):
                # Keep a Dify-generated correlation ID out of Google's replayed turn.
                content.parts[0].function_response.id = None
            message_contents.append(
                (content, False, isinstance(msg, UserPromptMessage))
            )

        ordinary_contents = [
            (content, is_user_message)
            for content, is_structured_system, is_user_message in message_contents
            if not is_structured_system
        ]
        promote_structured_system = (
            has_text_system_parts
            and not has_structured_system_fallback
            and not (model_parameters or {}).get(_DISABLE_SYSTEM_PROMOTION)
            and last_system_string != ""
            and ordinary_contents
            and ordinary_contents[0][1]
            and all(content.parts for content, _ in ordinary_contents)
        )

        if promote_structured_system:
            selected_contents = [
                content
                for content, is_structured_system, _ in message_contents
                if not is_structured_system
            ]
            superseded_scalar_parts = set(scalar_system_part_indexes[:-1])
            config.system_instruction = types.Content(
                parts=[
                    part
                    for index, part in enumerate(system_parts)
                    if index not in superseded_scalar_parts
                ]
            )
        else:
            selected_contents = [content for content, _, _ in message_contents]
            if last_system_string is not None:
                config.system_instruction = last_system_string

        contents = []
        for content in selected_contents:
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
        file_part_factory: GeminiFilePartFactory | None = None,
        api_key: str | None = None,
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

        file_factory = file_part_factory or GeminiFilePartFactory(
            genai_client=genai_client,
            file_server_url_prefix=file_server_url_prefix,
            cache=file_cache,
            mode=GeminiFileMode.from_parameters(model_parameters),
            api_key=api_key,
        )

        def build_parts(
            content: str | List[PromptMessageContentUnionTypes],
            *,
            is_assistant_tree: bool = False,
        ) -> List[types.Part]:
            if isinstance(content, str):
                content = [TextPromptMessageContent(data=content)]

            skip = 0
            if isinstance(message, AssistantPromptMessage):
                # Match across text blocks without coalescing visible parts or stripping media.
                # A placeholder keeps non-text parts from joining marker fragments or whitespace.
                text = "".join(
                    obj.data if obj.type == PromptMessageContentType.TEXT else "\0"
                    for obj in content
                )
                if match := re.match(r"^<think>.*?</think>\s*", text, flags=re.DOTALL):
                    skip = match.end()
                elif message.tool_calls and text.startswith("<think>"):
                    # A blocking thought-to-tool turn may not have a closing delimiter.
                    skip = len(text)

            parts_ = []
            for obj in content:
                if obj.type == PromptMessageContentType.TEXT:
                    text = obj.data[skip:]
                    skip = max(0, skip - len(obj.data))
                    if not text:
                        continue
                    _unverified_part = types.Part.from_text(text=text)
                else:
                    skip = max(0, skip - 1)
                    _unverified_part = file_factory.build_part(obj)
                    if not _unverified_part:
                        continue
                if is_assistant_tree:
                    _unverified_part.thought_signature = DEFAULT_THOUGHT_SIGNATURE
                parts_.append(_unverified_part)
            return parts_

        # Process different message types
        if isinstance(message, UserPromptMessage):
            return types.Content(role="user", parts=build_parts(message.content))

        elif isinstance(message, AssistantPromptMessage):
            parts = []

            if isinstance(message.opaque_body, dict):
                native = message.opaque_body.get("gemini_content")
                if isinstance(native, dict) and native.get("role") == "model":
                    content = types.Content.model_validate(native)
                    visible = (
                        message.content if isinstance(message.content, list) else []
                    )
                    images = (
                        item
                        for item in visible
                        if isinstance(item, ImagePromptMessageContent)
                    )
                    for part in content.parts or []:
                        blob = part.inline_data
                        if blob is not None and blob.data is None:
                            image = next(images, None)
                            if image is None:
                                raise InvokeBadRequestError(
                                    "Missing assistant image for Gemini conversation history"
                                )
                            blob.data = file_factory.read_payload(image).data
                    return content

            # Handle text content (remove thinking tags)
            if message.content:
                part = build_parts(message.content, is_assistant_tree=True)
                if part:
                    parts.extend(part)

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
            if isinstance(message.content, list):
                return types.Content(role="user", parts=build_parts(message.content))
            return None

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

    @staticmethod
    def _replay_body(parts: Sequence[types.Part]) -> dict | None:
        if not any(
            part.thought_signature
            or part.tool_call
            or part.tool_response
            or part.function_call
            or part.executable_code
            or part.code_execution_result
            for part in parts
        ):
            return None
        # Dify already carries the final images in order. Keep draft images only here.
        exclude_image_data = {
            index: {"inline_data": {"data"}}
            for index, part in enumerate(parts)
            if part.inline_data is not None and not part.thought
        }
        content = types.Content(role="model", parts=list(parts))
        return {
            "gemini_content": content.model_dump(
                mode="json", exclude_none=True, exclude={"parts": exclude_image_data}
            )
        }

    @staticmethod
    def _tool_input_sources(candidate: types.Candidate) -> set[str]:
        sources: set[str] = set()
        grounding = candidate.grounding_metadata
        if grounding:
            if grounding.web_search_queries:
                sources.add(types.ToolType.GOOGLE_SEARCH_WEB)
            if grounding.image_search_queries:
                sources.add(types.ToolType.GOOGLE_SEARCH_IMAGE)
        if (
            candidate.url_context_metadata
            and candidate.url_context_metadata.url_metadata
        ):
            sources.add(types.ToolType.URL_CONTEXT)
        parts = candidate.content.parts if candidate.content else None
        for part in parts or ():
            invocation = part.tool_call or part.tool_response
            if invocation and invocation.tool_type:
                sources.add(invocation.tool_type)
            if part.executable_code or part.code_execution_result:
                sources.add("code_execution")
        return sources

    def _generate_content_usage(
        self,
        model: str,
        credentials: dict,
        response: types.GenerateContentResponse,
        prompt_messages: list[PromptMessage],
        assistant: AssistantPromptMessage,
        requested_service_tier: types.ServiceTier | str | None,
        search_grounding_only: bool,
        tool_input_sources: set[str],
        model_version: str | None = None,
    ) -> LLMUsage | None:
        metadata = getattr(response, "usage_metadata", None)
        search_tokens = 0
        if strict_actual_usage(credentials):
            counts = generate_counts(metadata)
            if counts is None:
                return None
            prompt_tokens, completion_tokens = counts
        elif metadata is None:
            prompt_tokens = self.get_num_tokens(model, credentials, prompt_messages)
            completion_tokens = self.get_num_tokens(model, credentials, [assistant])
        else:
            prompt_tokens, completion_tokens = (
                self._calculate_tokens_from_usage_metadata(metadata)
            )
        if metadata is not None:
            if tool_input_sources:
                search_grounding_only = tool_input_sources <= {
                    types.ToolType.GOOGLE_SEARCH_WEB,
                    types.ToolType.GOOGLE_SEARCH_IMAGE,
                }
            if search_grounding_only:
                # Google Search charges per query. Keep retrieved tokens in usage only.
                search_tokens = metadata.tool_use_prompt_token_count or 0

        # Never pin a rolling alias to a historical rate. The SDK keeps token
        # counts and reports zero cost for an alias without a known price.
        billing_model = model
        if model in FLASH_ALIASES and model_version:
            version = model_version.removeprefix("models/")
            if not version.endswith("-latest") and any(
                schema.model == version for schema in self.model_schemas
            ):
                billing_model = version

        usage = self._calc_response_usage(
            model=billing_model,
            credentials=dict(credentials),
            prompt_tokens=prompt_tokens - search_tokens,
            completion_tokens=completion_tokens,
        )
        usage.prompt_tokens += search_tokens
        usage.total_tokens += search_tokens
        return self._apply_service_tier_pricing(
            usage, response, requested_service_tier, billing_model
        )

    def _handle_generate_response(
        self,
        model: str,
        credentials: dict,
        response: types.GenerateContentResponse,
        prompt_messages: list[PromptMessage],
        requested_service_tier: types.ServiceTier | str | None = None,
        search_grounding_only: bool = False,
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
        if strict_actual_usage(credentials) and not response.candidates:
            if generate_counts(response.usage_metadata) is None:
                raise InvokeBadRequestError(MISSING_USAGE_MESSAGE)
            raise InvokeBadRequestError("Gemini response contained no candidates")
        candidate = response.candidates[0]
        parts = candidate.content.parts if candidate.content else []
        assistant_prompt_message = self._parse_parts(parts)
        if model in GEMINI_4_MODELS or model in IMAGE_OUTPUT_RATES:
            assistant_prompt_message.opaque_body = self._replay_body(parts or [])

        usage = self._generate_content_usage(
            model,
            credentials,
            response,
            prompt_messages,
            assistant_prompt_message,
            requested_service_tier,
            search_grounding_only,
            self._tool_input_sources(candidate),
            model_version=getattr(response, "model_version", None),
        )
        if usage is None:
            raise InvokeBadRequestError(MISSING_USAGE_MESSAGE)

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
        search_grounding_only: bool = False,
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
        # while the generator is still active
        _client_ref = genai_client

        index = -1
        self.is_thinking = False
        response_message = AssistantPromptMessage(content=[])
        native_parts = []
        tool_input_sources = set()
        model_version = None

        if strict_actual_usage(credentials):
            response = with_terminal_usage(response)
        for chunk in response:
            # The version can arrive before the final usage event.
            model_version = getattr(chunk, "model_version", None) or model_version
            if not chunk.candidates:
                continue
            candidate = chunk.candidates[0]
            tool_input_sources.update(self._tool_input_sources(candidate))
            parts = candidate.content.parts if candidate.content else []
            if not parts and not candidate.finish_reason:
                continue
            message = self._parse_parts(parts)
            if model in GEMINI_4_MODELS or model in IMAGE_OUTPUT_RATES:
                native_parts.extend(parts or [])
                if candidate.finish_reason:
                    message.opaque_body = self._replay_body(native_parts)

            if candidate.finish_reason and self.is_thinking:
                message.content.append(TextPromptMessageContent(data="\n\n</think>"))
            response_message.content.extend(message.content)
            response_message.tool_calls.extend(message.tool_calls)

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
                usage = self._generate_content_usage(
                    model,
                    credentials,
                    chunk,
                    prompt_messages,
                    response_message,
                    requested_service_tier,
                    search_grounding_only,
                    tool_input_sources,
                    model_version=model_version,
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

    def _parse_parts(
        self, parts: Sequence[types.Part] | None, /
    ) -> AssistantPromptMessage:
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
                elif not part.thought and self.is_thinking:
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
                    function_call_id = (
                        f"gemini_call_{function_call_part.name}_{time.time_ns()}"
                    )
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
                        name=function_call_name,
                        arguments=json.dumps(function_call_args),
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
                    if part.thought:
                        continue
                    mime_subtype = mime_type.split("/", maxsplit=1)[-1]
                    contents.append(
                        ImagePromptMessageContent(
                            format=mime_subtype,
                            base64_data=base64.b64encode(data).decode(),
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
            content=contents,
            tool_calls=function_calls,  # type: ignore
        )
        return message

    def _code_block_mode_wrapper(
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
        if model_parameters.get("response_format"):
            model_parameters[_DISABLE_SYSTEM_PROMOTION] = True
        return super()._code_block_mode_wrapper(
            model=model,
            credentials=credentials,
            prompt_messages=prompt_messages,
            model_parameters=model_parameters,
            tools=tools,
            stop=stop,
            stream=stream,
            user=user,
        )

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
        result = self._generate(
            model,
            credentials,
            prompt_messages,
            model_parameters,
            tools,
            stop,
            stream,
            user,
        )

        if isinstance(result, Generator):
            return self._stream_with_error_mapping(result)
        return result

    def _stream_with_error_mapping(
        self, chunks: Generator[LLMResultChunk]
    ) -> Generator[LLMResultChunk]:
        # SDK 0.10 only maps exceptions raised before iteration starts.
        try:
            yield from chunks
        except InvokeError:
            raise
        except Exception as exc:
            raise self._transform_invoke_error(exc) from exc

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
        model_parameters = self._validate_feature_compatibility(
            model_parameters, tools, model=model
        )

        if model in NO_SAMPLING_OR_PREFILL_MODELS:
            for parameter in (
                "temperature",
                "top_p",
                "top_k",
                "thinking_budget",
                "thinking_mode",
            ):
                model_parameters.pop(parameter, None)

        # == Interactions API Routing == #
        # Gemini 3 models with json_schema + native tools use the
        # Interactions API, which supports combining structured output with
        # grounding/url_context/code_execution in a single call (the legacy
        # generateContent endpoint silently drops grounding instead).
        _is_gemini3 = self._is_gemini3(model)
        _has_json_schema = bool(model_parameters.get("json_schema"))
        _has_native_tools = any(
            model_parameters.get(f)
            for f in ["grounding", "url_context", "code_execution"]
        )
        _has_custom_tools = bool(tools)
        if (
            _is_gemini3
            and _has_json_schema
            and _has_native_tools
            and not _has_custom_tools
        ):
            return self._generate_via_interactions(
                model,
                credentials,
                prompt_messages,
                model_parameters,
                tools,
                stop,
                stream,
            )

        if model == "gemini-2.5-flash-image":
            model_parameters[_DISABLE_SYSTEM_PROMOTION] = True

        # == InitConfig == #

        config = types.GenerateContentConfig()
        genai_client = genai.Client(
            api_key=credentials["google_api_key"],
            http_options=types.HttpOptions(
                base_url=credentials.get("google_base_url", None),
                # High-resolution images and Gemini 4 reasoning can take several minutes.
                timeout=900_000 if model in GEMINI_4_MODELS or model in IMAGE_OUTPUT_RATES else None,
            ),
        )

        # == ChatConfig == #

        self._set_chat_parameters(
            config=config, model_parameters=model_parameters, stop=stop
        )
        self._set_service_tier(config=config, model_parameters=model_parameters)

        # Build contents from prompt messages
        file_server_url_prefix = credentials.get("file_url") or None
        contents = self._build_gemini_contents(
            prompt_messages=prompt_messages,
            genai_client=genai_client,
            config=config,
            file_server_url_prefix=file_server_url_prefix,
            model_parameters=model_parameters,
            api_key=credentials.get("google_api_key"),
        )

        # == ImageConfig == #

        self._set_image_config(
            config=config, model_parameters=model_parameters, model=model
        )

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
        self._set_tool_calling(
            config=config, model_parameters=model_parameters, tools=tools
        )

        # == InvokeModel == #

        # Handle empty contents scenario (e.g., only system instruction provided)
        # Gemini API requires at least one content in the conversation
        if not contents:
            if config.system_instruction:
                # When only system instruction is provided, add it as a user message
                instruction_parts = (
                    config.system_instruction.parts
                    if isinstance(config.system_instruction, types.Content)
                    else [types.Part.from_text(text=config.system_instruction)]
                )
                if isinstance(config.system_instruction, types.Content):
                    config.system_instruction = None
                contents = [
                    types.Content(
                        role="user",
                        parts=instruction_parts,
                    )
                ]
            else:
                raise InvokeBadRequestError(
                    "No valid content to send to Gemini API. "
                    "Please provide at least one user message with content."
                )

        last_nonempty_content = next(
            (content for content in reversed(contents) if content.parts), None
        )
        self._validate_no_assistant_prefill(
            model,
            last_nonempty_content.role if last_nonempty_content else None,
        )

        # Optional: attach Dify app_id as Gemini labels for Cloud Billing
        # breakdown. Default disabled; opt-in via the enable_request_metadata
        # credential. Scoped to the generate_content route only; the
        # Interactions API below does not surface labels in its billing
        # breakdown, so it is intentionally left untouched.
        from ._labels import apply_dify_labels_if_enabled

        apply_dify_labels_if_enabled(config, credentials)

        search_grounding_only = bool(model_parameters.get("grounding")) and not (
            model_parameters.get("url_context")
            or model_parameters.get("code_execution")
        )
        models = (
            StrictModels(genai_client)
            if strict_actual_usage(credentials)
            else genai_client.models
        )
        if stream:
            response = models.generate_content_stream(
                model=model, contents=contents, config=config
            )
            return self._handle_generate_stream_response(
                model,
                credentials,
                response,
                prompt_messages,
                genai_client,
                config.service_tier,
                search_grounding_only=search_grounding_only,
            )

        response = models.generate_content(
            model=model, contents=contents, config=config
        )
        return self._handle_generate_response(
            model,
            credentials,
            response,
            prompt_messages,
            config.service_tier,
            search_grounding_only=search_grounding_only,
        )

    # ---- Interactions API (Gemini 3 json_schema + native tools) ---- #

    def _generate_via_interactions(
        self,
        model: str,
        credentials: dict,
        prompt_messages: list[PromptMessage],
        model_parameters: Mapping[str, Any],
        tools: Optional[list[PromptMessageTool]] = None,
        stop: Optional[list[str]] = None,
        stream: bool = True,
    ) -> Union[LLMResult, Generator[LLMResultChunk]]:
        """Generate via the Interactions API (``client.interactions.create``).

        Used for Gemini 3 models when ``json_schema`` + native tools
        (grounding, url_context, code_execution) are active together. The
        Interactions API supports this combination natively; the legacy
        ``generateContent`` endpoint does not — it silently drops grounding
        (google-gemini/cookbook#1274).
        """
        genai_client = genai.Client(
            api_key=credentials["google_api_key"],
            http_options=types.HttpOptions(
                base_url=credentials.get("google_base_url", None)
            ),
        )

        # Build contents via existing method. ``config`` is only needed so
        # that ``_build_gemini_contents`` can capture ``system_instruction``
        # as a side-effect.
        config = types.GenerateContentConfig()
        self._set_service_tier(config=config, model_parameters=model_parameters)
        requested_service_tier = config.service_tier
        file_server_url_prefix = credentials.get("file_url") or None
        contents = self._build_gemini_contents(
            prompt_messages=prompt_messages,
            genai_client=genai_client,
            config=config,
            file_server_url_prefix=file_server_url_prefix,
            model_parameters=model_parameters,
            api_key=credentials.get("google_api_key"),
        )

        # Extract system_instruction defensively (str or Content -> str)
        system_instruction = None
        if config.system_instruction:
            if isinstance(config.system_instruction, str):
                system_instruction = config.system_instruction
            elif (
                hasattr(config.system_instruction, "parts")
                and config.system_instruction.parts
            ):
                _parts_text = [
                    p.text
                    for p in config.system_instruction.parts
                    if hasattr(p, "text") and p.text
                ]
                system_instruction = "\n".join(_parts_text) if _parts_text else None

        # Build tools in Interactions API dict format
        interactions_tools = []
        if model_parameters.get("grounding"):
            interactions_tools.append({"type": "google_search"})
        if model_parameters.get("url_context"):
            interactions_tools.append({"type": "url_context"})
        if model_parameters.get("code_execution"):
            interactions_tools.append({"type": "code_execution"})

        # Build response_format from json_schema.
        # The Interactions API expects a single dict (not a list) with
        # mime_type INSIDE it. Do NOT pass response_mime_type as a
        # separate top-level kwarg.
        response_format = None
        if schema := model_parameters.get("json_schema"):
            if isinstance(schema, str):
                try:
                    schema = json.loads(schema)
                except (TypeError, ValueError) as exc:
                    raise InvokeError("Invalid JSON Schema format") from exc
            response_format = {
                "type": "text",
                "mime_type": "application/json",
                "schema": schema,
            }

        # Build generation_config (Interactions API subset). Sampling fields and
        # thinking budgets are unavailable here. Media resolution belongs on
        # individual Interactions image/video content blocks.
        gen_config: dict = {}
        if model_parameters.get("max_output_tokens") is not None:
            gen_config["max_output_tokens"] = int(model_parameters["max_output_tokens"])
        if stop:
            gen_config["stop_sequences"] = stop
        if _tl := model_parameters.get("thinking_level"):
            _level_map = {
                "minimal": "minimal",
                "low": "low",
                "medium": "medium",
                "high": "high",
            }
            gen_config["thinking_level"] = _level_map.get(
                str(_tl).strip().lower(), "medium"
            )
        if (include_thoughts := model_parameters.get("include_thoughts")) is not None:
            gen_config["thinking_summaries"] = "auto" if include_thoughts else "none"

        media_resolution = (
            str(model_parameters.get("media_resolution", "")).strip().lower()
        )
        if media_resolution not in {"low", "medium", "high"}:
            media_resolution = ""

        # Handle empty contents (system-instruction-only)
        if not contents and system_instruction:
            contents = [
                types.Content(
                    role="user",
                    parts=[types.Part.from_text(text=system_instruction)],
                )
            ]

        # Convert generateContent Content objects to Interactions API Step
        # format. The Interactions API rejects types.Content with
        # "Unknown parameter 'parts'" — it expects:
        #   [{"type": "user_input"/"model_output",
        #     "content": [{"type": "text", "text": "..."}]}]
        _interactions_input = []
        for _content in contents:
            _step_type = "model_output" if _content.role == "model" else "user_input"
            _step_content = []
            for _part in _content.parts:
                if hasattr(_part, "text") and _part.text:
                    _step_content.append({"type": "text", "text": _part.text})
                elif hasattr(_part, "inline_data") and _part.inline_data:
                    _inline = _part.inline_data
                    _mime = (
                        (_inline.mime_type or "")
                        .split(";", maxsplit=1)[0]
                        .strip()
                        .lower()
                    )
                    _b64 = (
                        base64.b64encode(_inline.data).decode() if _inline.data else ""
                    )
                    _block = _interactions_media_block(_mime)
                    if _block is None:
                        raise InvokeBadRequestError(
                            f"Unsupported file type '{_mime}' for the Gemini "
                            "Interactions API"
                        )
                    if _block == "text":
                        if _inline.data:
                            # Never drop the user's file: replace undecodable
                            # bytes instead of swallowing the error.
                            _step_content.append(
                                {
                                    "type": "text",
                                    "text": _inline.data.decode(
                                        "utf-8", errors="replace"
                                    ),
                                }
                            )
                    else:
                        _step_content.append(
                            {
                                "type": _block,
                                "mime_type": _mime,
                                "data": _b64,
                            }
                        )
                elif hasattr(_part, "file_data") and _part.file_data:
                    # Files API uploads are referenced by URI, not embedded data
                    _fd = _part.file_data
                    _file_uri = getattr(_fd, "file_uri", None) or ""
                    _fd_mime = (
                        (getattr(_fd, "mime_type", None) or "")
                        .split(";", maxsplit=1)[0]
                        .strip()
                        .lower()
                    )
                    _block = _interactions_media_block(_fd_mime)
                    if _block is None:
                        raise InvokeBadRequestError(
                            f"Unsupported file type '{_fd_mime}' for the Gemini "
                            "Interactions API"
                        )
                    if _block == "text":
                        # TextContent in the Interactions API only accepts
                        # inline text, not a Files API URI. Silently dropping
                        # the user's file would lose prompt data; fail loudly.
                        raise InvokeBadRequestError(
                            "Text files uploaded via the Files API cannot be "
                            "referenced by URI on the Gemini Interactions API. "
                            "Enable 'use_inline_file' to send text documents."
                        )
                    _step_content.append(
                        {
                            "type": _block,
                            "mime_type": _fd_mime,
                            "uri": _file_uri,
                        }
                    )
            if media_resolution:
                if any(part["type"] == "document" for part in _step_content):
                    raise InvokeError(
                        "media_resolution is not supported for document inputs "
                        "on the Gemini Interactions API"
                    )
                for part in _step_content:
                    if part["type"] in {"image", "video"}:
                        part["resolution"] = media_resolution
            if _step_content:
                _interactions_input.append(
                    {"type": _step_type, "content": _step_content}
                )

        self._validate_no_assistant_prefill(
            model,
            _interactions_input[-1]["type"] if _interactions_input else None,
        )

        # Assemble kwargs for interactions.create()
        kwargs: dict = {
            "model": model,
            "input": _interactions_input,
            "store": False,  # Dify manages conversation history
        }
        if system_instruction:
            kwargs["system_instruction"] = system_instruction
        if interactions_tools:
            kwargs["tools"] = interactions_tools
        if response_format:
            kwargs["response_format"] = response_format
        if gen_config:
            kwargs["generation_config"] = gen_config
        if (
            requested_service_tier
            and requested_service_tier != types.ServiceTier.UNSPECIFIED
        ):
            kwargs["service_tier"] = requested_service_tier.value

        interactions = (
            StrictInteractions(genai_client)
            if strict_actual_usage(credentials)
            else genai_client.interactions
        )
        if stream:
            _response = interactions.create(stream=True, **kwargs)
            return self._handle_interactions_stream_response(
                model,
                credentials,
                _response,
                prompt_messages,
                genai_client,
                requested_service_tier,
            )

        _interaction = interactions.create(**kwargs)
        return self._handle_interactions_response(
            model,
            credentials,
            _interaction,
            prompt_messages,
            requested_service_tier,
        )

    def _handle_interactions_response(
        self,
        model: str,
        credentials: dict,
        interaction: Any,
        prompt_messages: list[PromptMessage],
        requested_service_tier: types.ServiceTier | str | None = None,
    ) -> LLMResult:
        """Handle Interactions API non-streaming response."""
        steps = getattr(interaction, "steps", None) or []
        thought_text = "".join(
            _part.text
            for _step in steps
            if getattr(_step, "type", None) == "thought"
            for _part in (getattr(_step, "summary", None) or [])
            if getattr(_part, "type", None) == "text" and getattr(_part, "text", None)
        )
        text = getattr(interaction, "output_text", None) or ""
        if not text:
            text = "".join(
                _part.text
                for _step in steps
                if getattr(_step, "type", None) == "model_output"
                for _part in (getattr(_step, "content", None) or [])
                if getattr(_part, "type", None) == "text"
                and getattr(_part, "text", None)
            )

        content = []
        if thought_text:
            content.append(
                TextPromptMessageContent(data=f"<think>\n\n{thought_text}\n\n</think>")
            )
        if text:
            content.append(TextPromptMessageContent(data=text))
        assistant_prompt_message = AssistantPromptMessage(content=content)

        _usage_obj = getattr(interaction, "usage", None)
        if strict_actual_usage(credentials):
            counts = interaction_counts(_usage_obj)
            if counts is None:
                raise InvokeBadRequestError(MISSING_USAGE_MESSAGE)
            prompt_tokens, completion_tokens = counts
        else:
            prompt_tokens, completion_tokens = self._legacy_interaction_counts(
                _usage_obj
            )
            if prompt_tokens == 0 or completion_tokens == 0:
                prompt_tokens = self.get_num_tokens(model, credentials, prompt_messages)
                completion_tokens = self.get_num_tokens(
                    model, credentials, [assistant_prompt_message]
                )

        usage = self._calc_response_usage(
            model=model,
            credentials=dict(credentials),
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
        )
        usage = self._apply_service_tier_pricing(
            usage, interaction, requested_service_tier
        )

        return LLMResult(
            model=model,
            prompt_messages=prompt_messages,
            message=assistant_prompt_message,
            usage=usage,
        )

    @staticmethod
    def _legacy_interaction_counts(usage: Any) -> tuple[int, int]:
        if not usage:
            return 0, 0
        return getattr(usage, "total_input_tokens", 0) or 0, (
            (getattr(usage, "total_output_tokens", 0) or 0)
            + (getattr(usage, "total_thought_tokens", 0) or 0)
        )

    def _handle_interactions_stream_response(
        self,
        model: str,
        credentials: dict,
        response: Any,
        prompt_messages: list[PromptMessage],
        genai_client: Any = None,
        requested_service_tier: types.ServiceTier | str | None = None,
    ) -> Generator[LLMResultChunk]:
        """Handle Interactions API streaming response (SSE events).

        Keeps a reference to ``genai_client`` to prevent garbage collection
        from closing the HTTP connection while the stream is still active.
        """
        _client_ref = genai_client
        index = -1
        is_thinking = False
        strict = strict_actual_usage(credentials)
        cumulative: tuple[int, int] | None = (0, 0)

        try:
            for event in response:
                event_type = getattr(event, "event_type", None) or getattr(
                    event, "type", None
                )

                if event_type in ("step.delta", "content.delta"):
                    delta = getattr(event, "delta", None)
                    if delta:
                        delta_type = getattr(delta, "type", None) or (
                            delta.get("type") if isinstance(delta, dict) else None
                        )
                        text_chunk = ""
                        if delta_type == "thought_summary":
                            summary = getattr(delta, "content", None) or (
                                delta.get("content")
                                if isinstance(delta, dict)
                                else None
                            )
                            text_chunk = getattr(summary, "text", "") or (
                                summary.get("text", "")
                                if isinstance(summary, dict)
                                else ""
                            )
                            if text_chunk and not is_thinking:
                                text_chunk = f"<think>\n\n{text_chunk}"
                                is_thinking = True
                        elif delta_type == "text":
                            text_chunk = getattr(delta, "text", "") or (
                                delta.get("text", "") if isinstance(delta, dict) else ""
                            )
                            if text_chunk and is_thinking:
                                text_chunk = f"\n\n</think>{text_chunk}"
                                is_thinking = False
                        if text_chunk:
                            index += 1
                            message = AssistantPromptMessage(
                                content=[TextPromptMessageContent(data=text_chunk)]
                            )
                            yield LLMResultChunk(
                                model=model,
                                prompt_messages=list(prompt_messages),
                                delta=LLMResultChunkDelta(index=index, message=message),
                            )

                elif event_type in ("interaction.completed", "interaction.complete"):
                    _interaction_evt = getattr(event, "interaction", None) or event
                    _usage_obj = (
                        getattr(_interaction_evt, "usage", None)
                        if _interaction_evt
                        else None
                    )

                    if strict:
                        # Interactions reports each continuation separately.
                        # A missing count on any hop invalidates the total.
                        counts = interaction_counts(_usage_obj)
                        if counts is None or cumulative is None:
                            cumulative = None
                        else:
                            cumulative = (
                                cumulative[0] + counts[0],
                                cumulative[1] + counts[1],
                            )
                        if (
                            getattr(_interaction_evt, "status", None)
                            == "requires_continuation"
                        ):
                            continue
                        counts = cumulative
                    else:
                        counts = self._legacy_interaction_counts(_usage_obj)

                    usage = None
                    if counts is not None:
                        usage = self._calc_response_usage(
                            model=model,
                            credentials=dict(credentials),
                            prompt_tokens=counts[0],
                            completion_tokens=counts[1],
                        )
                        usage = self._apply_service_tier_pricing(
                            usage, _interaction_evt, requested_service_tier
                        )

                    final_content = []
                    if is_thinking:
                        final_content.append(
                            TextPromptMessageContent(data="\n\n</think>")
                        )
                        is_thinking = False

                    yield LLMResultChunk(
                        model=model,
                        prompt_messages=list(prompt_messages),
                        delta=LLMResultChunkDelta(
                            index=max(0, index),
                            message=AssistantPromptMessage(content=final_content),
                            finish_reason="stop",
                            usage=usage,
                        ),
                    )

                elif event_type == "error":
                    _err = getattr(event, "error", None)
                    _err_msg = (
                        getattr(_err, "message", None) or str(_err)
                        if _err
                        else "Unknown Interactions API error"
                    )
                    raise InvokeError(f"Interactions API error: {_err_msg}")
        except (InvokeError, errors.APIError, InteractionsAPIStatusError):
            raise
        except Exception as exc:
            raise InvokeError(f"Interactions API stream error: {exc}") from exc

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
        Validate model credentials using actual LLM generation API
        to ensure credentials work for real usage.

        :param model: model name
        :param credentials: model credentials
        :return:
        """
        try:
            genai_client = genai.Client(
                api_key=credentials["google_api_key"],
                http_options=types.HttpOptions(
                    base_url=credentials.get("google_base_url", None)
                ),
            )
            # Use generate_content instead of count_tokens to validate credentials
            # This ensures the credentials can actually be used for LLM generation
            # Nano Banana image models do not support max_output_tokens (the API
            # can reject the request), so it is omitted for those models.
            config = (
                types.GenerateContentConfig()
                if model in IMAGE_GENERATION_MODELS
                else types.GenerateContentConfig(max_output_tokens=20)
            )
            genai_client.models.generate_content(
                model=model,
                contents="ping",
                config=config,
            )
        except Exception as ex:
            raise CredentialsValidateFailedError(str(ex))
