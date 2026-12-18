# standard import
import base64
import json
import logging
import re
from collections.abc import Generator
from typing import Optional, Union, cast

# 3rd import
import boto3  # type: ignore
from botocore.config import Config  # type: ignore
from botocore.credentials import Credentials as BotocoreCredentials  # type: ignore
from botocore.exceptions import (  # type: ignore
    ClientError,
    EndpointConnectionError,
    NoRegionError,
    ServiceNotInRegionError,
    UnknownServiceError,
)

from dify_plugin import LargeLanguageModel
from dify_plugin.entities import I18nObject
from dify_plugin.entities.model import (
    AIModelEntity,
    FetchFrom,
    ModelType,
    PriceConfig,
)
from dify_plugin.entities.model.llm import (
    LLMMode,
    LLMResult,
    LLMResultChunk,
    LLMResultChunkDelta,
)
from dify_plugin.entities.model.message import (
    AssistantPromptMessage,
    ImagePromptMessageContent,
    DocumentPromptMessageContent,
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

from provider.get_bedrock_client import get_bedrock_client
from .cache_config import is_cache_supported, get_cache_config
from . import model_ids
from utils.inference_profile import (
    get_inference_profile_info,
    validate_inference_profile,
    extract_model_info_from_profile
)
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(name)s - %(levelname)s - %(message)s')

logger = logging.getLogger(__name__)


class _StaticCredentialsProvider:
    """Minimal credentials provider for aws-bedrock-token-generator.

    ``provide_token()`` requires an object with ``load()`` (a CredentialProvider).
    Passing a raw ``botocore.credentials.Credentials`` raises AttributeError.
    """

    def __init__(self, access_key: str, secret_key: str, token: Optional[str] = None):
        session_token = (token or "").strip() or None
        self._credentials = BotocoreCredentials(
            access_key=access_key,
            secret_key=secret_key,
            token=session_token,
        )

    def load(self) -> BotocoreCredentials:
        return self._credentials


ANTHROPIC_BLOCK_MODE_PROMPT = """You should always follow the instructions and output a valid {{block}} object.
The structure of the {{block}} object you can found in the instructions, use {"answer": "$your_answer"} as the default structure
if you are not sure about the structure.

<instructions>
{{instructions}}
</instructions>
"""  # noqa: E501

class BedrockLargeLanguageModel(LargeLanguageModel):
    # please refer to the documentation: https://docs.aws.amazon.com/bedrock/latest/userguide/conversation-inference.html
    # TODO There is invoke issue: context limit on Cohere Model, will add them after fixed.
    CONVERSE_API_ENABLED_MODEL_INFO = [
        {"prefix": "qwen.qwen3", "support_system_prompts": True, "support_tool_use": False},
        {"prefix": "openai.gpt", "support_system_prompts": True, "support_tool_use": True},
        {"prefix": "deepseek.v3-v1:0", "support_system_prompts": True, "support_tool_use": False},
        {"prefix": "deepseek.v3.2", "support_system_prompts": True, "support_tool_use": True},
        {"prefix": "us.deepseek", "support_system_prompts": True, "support_tool_use": False},
        {"prefix": "global.anthropic.claude", "support_system_prompts": True, "support_tool_use": True},
        {"prefix": "us.anthropic.claude", "support_system_prompts": True, "support_tool_use": True},
        {"prefix": "eu.anthropic.claude", "support_system_prompts": True, "support_tool_use": True},
        {"prefix": "apac.anthropic.claude", "support_system_prompts": True, "support_tool_use": True},
        {"prefix": "jp.anthropic.claude", "support_system_prompts": True, "support_tool_use": True},
        {"prefix": "au.anthropic.claude", "support_system_prompts": True, "support_tool_use": True},
        {"prefix": "anthropic.claude", "support_system_prompts": True, "support_tool_use": True},
        {"prefix": "amazon.nova", "support_system_prompts": True, "support_tool_use": True},
        {"prefix": "us.amazon.nova", "support_system_prompts": True, "support_tool_use": True},
        {"prefix": "eu.amazon.nova", "support_system_prompts": True, "support_tool_use": True},
        {"prefix": "apac.amazon.nova", "support_system_prompts": True, "support_tool_use": True},
        {"prefix": "us.meta.llama", "support_system_prompts": True, "support_tool_use": True},
        {"prefix": "eu.meta.llama", "support_system_prompts": True, "support_tool_use": True},
        {"prefix": "apac.meta.llama", "support_system_prompts": True, "support_tool_use": True},
        {"prefix": "meta.llama", "support_system_prompts": True, "support_tool_use": False},
        {"prefix": "mistral.mistral-7b-instruct", "support_system_prompts": False, "support_tool_use": False},
        {"prefix": "mistral.mixtral-8x7b-instruct", "support_system_prompts": False, "support_tool_use": False},
        {"prefix": "mistral.mistral-large", "support_system_prompts": True, "support_tool_use": True},
        {"prefix": "mistral.mistral-small", "support_system_prompts": True, "support_tool_use": True},
        {"prefix": "cohere.command-r", "support_system_prompts": True, "support_tool_use": True},
        {"prefix": "amazon.titan", "support_system_prompts": False, "support_tool_use": False},
        {"prefix": "ai21.jamba-1-5", "support_system_prompts": True, "support_tool_use": False},
    ]

    # Models that require the bedrock-mantle endpoint with the OpenAI Responses API.
    # These do NOT go through the standard Converse API path.
    # GPT-6 takes the same Responses API path, sent to bedrock-runtime with an
    # inference profile instead (see _generate_with_responses_api).
    _BEDROCK_MANTLE_MODEL_IDS: frozenset = frozenset({
        "openai.gpt-6.1-sol",
        "openai.gpt-6-sol",
        "openai.gpt-6-luna",
        "openai.gpt-6-astra",
        "openai.gpt-5.6-sol",
        "openai.gpt-5.6-terra",
        "openai.gpt-5.6-luna",
        "openai.gpt-5.5",
        "openai.gpt-5.4",
    })

    @staticmethod
    def _is_bedrock_mantle_model(model_id: str) -> bool:
        return model_id in BedrockLargeLanguageModel._BEDROCK_MANTLE_MODEL_IDS

    @staticmethod
    def _find_model_info(model_id):
        for model in BedrockLargeLanguageModel.CONVERSE_API_ENABLED_MODEL_INFO:
            if model_id.startswith(model["prefix"]):
                return model
        logger.info(f"current model id: {model_id} did not support by Converse API")
        return None

    # ------------------------------------------------------------------
    # Claude 5 (Sonnet 5 / Fable 5) refusal handling
    # The models' safety classifiers block requests (materially more frequent
    # on Fable 5). The model card documents stop_reason "refusal" for the
    # native Messages API; the Converse StopReason enum has no "refusal"
    # (live-verified) — a classifier block is expected to surface as
    # "content_filtered", with native stop_details available only when
    # additionalModelResponseFieldPaths requests it. Both signals are checked;
    # Task 7 live verification prunes this set.
    # https://docs.aws.amazon.com/bedrock/latest/userguide/model-card-anthropic-claude-fable-5.html
    # ------------------------------------------------------------------
    CLAUDE5_REFUSAL_STOP_REASONS = ("refusal", "content_filtered")
    CLAUDE5_RESPONSE_FIELD_PATHS = ["/stop_details"]
    CLAUDE5_FALLBACK_MODEL_NAME = "Claude 4.8 Opus"

    @staticmethod
    def _is_claude5_refusal(stop_reason, additional_fields) -> bool:
        """True when a Converse outcome is a Claude 5 safety-classifier block."""
        if stop_reason in BedrockLargeLanguageModel.CLAUDE5_REFUSAL_STOP_REASONS:
            return True
        if additional_fields and additional_fields.get("stop_details"):
            return True
        return False

    @staticmethod
    def _extract_refusal_detail(response: dict) -> str:
        """Best-effort extraction of refusal category/explanation from a Converse response."""
        try:
            fields = response.get("additionalModelResponseFields") or {}
            details = fields.get("stop_details") or fields.get("stopDetails") or {}
            category = details.get("category")
            explanation = details.get("explanation")
            parts = [p for p in (category, explanation) if p]
            if parts:
                return "; ".join(parts)
        except Exception:  # noqa: BLE001 - diagnostics only, never fail here
            pass
        return "no further details provided by the API"

    @staticmethod
    def _claude5_refusal_error(model_id: str, detail: str, fallback_attempted: bool) -> InvokeError:
        if fallback_attempted:
            hint = (
                "The refusal occurred after partial output was already streamed, "
                "so automatic fallback to Claude 4.8 Opus was not possible."
            )
        else:
            hint = (
                "Enable 'Refusal Fallback to Claude 4.8 Opus' to retry refused "
                "requests automatically, or rephrase the request."
            )
        return InvokeError(
            f"{model_id} refused this request via its safety classifiers "
            f"({detail}). {hint}"
        )

    @staticmethod
    def _wrap_claude5_stream(stream_gen, fallback_factory, model_id):
        """
        Wrap a Claude 5 converse stream to handle safety-classifier refusals.

        - Refusal BEFORE any content chunk was yielded: if fallback_factory is
          provided, silently restart on the fallback stream; otherwise raise.
        - Refusal AFTER content was yielded: always raise (chunks cannot be
          retracted from the Dify stream).
        """
        saw_content = False
        for chunk in stream_gen:
            delta = chunk.delta
            finish_reason = delta.finish_reason if delta else None
            if finish_reason in BedrockLargeLanguageModel.CLAUDE5_REFUSAL_STOP_REASONS:
                detail = f"stop reason: {finish_reason}; see plugin logs"
                if not saw_content and fallback_factory is not None:
                    logger.warning(
                        f"[REFUSAL FALLBACK] {model_id} refused before producing output; "
                        f"restarting stream on Claude 4.8 Opus"
                    )
                    yield from fallback_factory()
                    return
                raise BedrockLargeLanguageModel._claude5_refusal_error(
                    model_id, detail, fallback_attempted=saw_content
                )
            if delta and delta.message and delta.message.content:
                saw_content = True
            yield chunk

    _THINK_TAG_RE = re.compile(r"<think>.*?</think>\s*", re.DOTALL)

    @classmethod
    def _strip_think_tags(cls, text: str) -> str:
        """Remove folded ``<think>...</think>`` reasoning blocks from assistant history text."""
        if "<think>" not in text:
            return text
        return cls._THINK_TAG_RE.sub("", text)

    @staticmethod
    def _fold_reasoning_content(content: list) -> tuple[list, str]:
        """
        Split a non-streaming Converse content list into non-reasoning blocks and
        a ``<think>`` prefix built from any ``reasoningContent`` blocks.

        Adaptive-thinking models may return reasoningContent blocks in
        non-streaming responses; folding them into <think> text (mirrors the
        streaming handler) avoids crashing on unknown block shapes downstream.

        :return: (content without reasoning blocks, reasoning_prefix)
        """
        reasoning_texts = [
            block["reasoningContent"]["reasoningText"]["text"]
            for block in content
            if isinstance(block, dict)
            and isinstance(block.get("reasoningContent"), dict)
            and isinstance(block["reasoningContent"].get("reasoningText"), dict)
            and isinstance(block["reasoningContent"]["reasoningText"].get("text"), str)
            and block["reasoningContent"]["reasoningText"]["text"]
        ]
        filtered = [b for b in content if not isinstance(b, dict) or "reasoningContent" not in b]
        reasoning_prefix = f"<think>\n{''.join(reasoning_texts)}\n</think>\n" if reasoning_texts else ""
        return filtered, reasoning_prefix

    @staticmethod
    def _claude5_fallback_call_inputs(parameters: dict, credentials: dict) -> tuple[dict, dict, str]:
        """Build (params, credentials, model_id) for the Opus 4.8 fallback call."""
        fallback_model_id = model_ids.get_claude5_fallback_model_id(parameters["modelId"])
        fb_params = {**parameters, "modelId": fallback_model_id}
        # stop_details paths are Claude-5-specific; drop for the fallback model
        fb_params.pop("additionalModelResponseFieldPaths", None)
        fb_credentials = {**credentials}
        fb_credentials["model_parameters"] = {
            **credentials.get("model_parameters", {}),
            "model_name": BedrockLargeLanguageModel.CLAUDE5_FALLBACK_MODEL_NAME,
        }
        return fb_params, fb_credentials, fallback_model_id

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
    ) -> Union[LLMResult, Generator]:
        """
        Code block mode wrapper for invoking large language model
        """
        # When Dify's structured output is enabled, the Dify backend detects the "json_schema"
        # parameter in the model YAML and passes the user-defined schema via model_parameters.
        # We intercept it here and forward it to Bedrock's native outputConfig (Converse API),
        # which uses constrained decoding to guarantee schema-compliant JSON output.
        if model_parameters.get("json_schema"):
            model_parameters.pop("response_format", None)
            model_parameters["_structured_output_schema"] = model_parameters.pop("json_schema")
        elif model_parameters.get("response_format") and credentials.get("inference_profile_id"):
            # Resolve profile capabilities before consuming response_format.
            return self._invoke(model, credentials, prompt_messages, model_parameters, tools, stop, stream, user)
        elif model_parameters.get("response_format"):
            stop = stop or []
            if "```\n" not in stop:
                stop.append("```\n")
            if "\n```" not in stop:
                stop.append("\n```")
            response_format = model_parameters.pop("response_format")
            format_prompt = SystemPromptMessage(
                content=ANTHROPIC_BLOCK_MODE_PROMPT.replace("{{instructions}}", prompt_messages[0].content).replace(
                    "{{block}}", response_format
                )
            )
            if len(prompt_messages) > 0 and isinstance(prompt_messages[0], SystemPromptMessage):
                prompt_messages[0] = format_prompt
            else:
                prompt_messages.insert(0, format_prompt)
            prompt_messages.append(AssistantPromptMessage(content=f"\n```{response_format}"))
        return self._invoke(model, credentials, prompt_messages, model_parameters, tools, stop, stream, user)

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
        # Check if this is an inference profile model
        inference_profile_id = credentials.get("inference_profile_id")
        if inference_profile_id:
            # For inference profiles, we must use the converse API
            try:
                model_info = self._get_model_info(model, credentials, model_parameters)
                if model_info:
                    # Native Bedrock Structured Outputs: json_schema takes priority.
                    # Same logic as _code_block_mode_wrapper — intercept the schema before
                    # the legacy response_format handling runs.
                    if model_parameters.get("json_schema"):
                        model_parameters.pop("response_format", None)
                        model_parameters["_structured_output_schema"] = model_parameters.pop("json_schema")
                    # Handle response_format for inference profiles only if underlying model is Anthropic
                    elif model_parameters.get("response_format"):
                        # Check if the underlying model is Anthropic based
                        profile_info = get_inference_profile_info(inference_profile_id, credentials)
                        underlying_models = profile_info.get("models", [])
                        is_anthropic = False

                        if underlying_models:
                            first_model_arn = underlying_models[0].get("modelArn", "")
                            if "foundation-model/" in first_model_arn:
                                underlying_model_id = first_model_arn.split("foundation-model/")[1]
                                is_anthropic = "anthropic.claude" in underlying_model_id

                        if is_anthropic:
                            stop = stop or []
                            if "```\n" not in stop:
                                stop.append("```\n")
                            if "\n```" not in stop:
                                stop.append("\n```")
                            response_format = model_parameters.pop("response_format")
                            instructions = (
                                prompt_messages[0].content
                                if prompt_messages and isinstance(prompt_messages[0], SystemPromptMessage)
                                else ""
                            )
                            format_prompt = SystemPromptMessage(
                                content=ANTHROPIC_BLOCK_MODE_PROMPT.replace("{{instructions}}", instructions).replace(
                                    "{{block}}", response_format
                                )
                            )
                            if prompt_messages and isinstance(prompt_messages[0], SystemPromptMessage):
                                prompt_messages[0] = format_prompt
                            else:
                                prompt_messages.insert(0, format_prompt)
                            # Claude 4.6+ rejects assistant prefill.
                            version = re.search(r"claude-(?:(?:opus|sonnet|haiku|fable|mythos)-)?(\d+)(?:-(\d+))?", underlying_model_id)
                            supports_prefill = True
                            if version:
                                major, minor = int(version[1]), int(version[2] or 0)
                                supports_prefill = (major, minor) < (4, 6)
                            if supports_prefill:
                                prompt_messages.append(AssistantPromptMessage(content=f"\n```{response_format}"))
                        else:
                            # For non-Anthropic models, just remove response_format parameter
                            model_parameters.pop("response_format", None)

                    return self._generate_with_converse(
                        model_info, credentials, prompt_messages, model_parameters, stop, stream, user, tools, model
                    )
                else:
                    raise InvokeError(f"Could not get model information for inference profile {inference_profile_id}")
            except Exception as e:
                logger.error(f"Failed to invoke inference profile: {str(e)}")
                raise InvokeError(f"Failed to invoke inference profile {inference_profile_id}: {str(e)}")
        else:
            # Check for bedrock-mantle models (GPT-5.5, GPT-5.4) before attempting Converse API.
            # These models use a different endpoint and the OpenAI Responses API.
            _model_name = model_parameters.get('model_name')
            if _model_name:
                _candidate_id = model_ids.get_model_id(model, _model_name)
                if _candidate_id and self._is_bedrock_mantle_model(_candidate_id):
                    return self._generate_with_responses_api(
                        _candidate_id, credentials, prompt_messages, model_parameters, stop, stream, user, tools
                    )

            # Traditional model - try converse API first, then fall back if needed
            model_info = self._get_model_info(model, credentials, model_parameters)
            if model_info:
                return self._generate_with_converse(
                    model_info, credentials, prompt_messages, model_parameters, stop, stream, user, tools, model
                )

            # Fallback to traditional model ID for non-converse API models
            model_name = model_parameters.get('model_name')
            if not model_name:
                raise InvokeError("Model name is required for non-converse API models")

        model_id = model_ids.get_model_id(model, model_name)
        # Store model_name in credentials for pricing calculation
        credentials_with_model = credentials.copy()
        credentials_with_model['model_parameters'] = {'model_name': model_name}
        return self._generate(model_id, credentials_with_model, prompt_messages, model_parameters, stop, stream, user)

    def _get_model_info(self, model: str, credentials: dict, model_parameters: dict) -> dict:
        """
        Get model information for converse API

        :param model: model name
        :param credentials: model credentials
        :param model_parameters: model parameters
        :return: model info dict with model ID and capabilities
        """
        inference_profile_id = credentials.get("inference_profile_id")
        if inference_profile_id:
            # Get the full ARN from the profile ID
            profile_info = get_inference_profile_info(inference_profile_id, credentials)
            profile_arn = profile_info.get("inferenceProfileArn")

            if not profile_arn:
                raise InvokeError(f"Could not get ARN for inference profile {inference_profile_id}")

            # Use inference profile ARN as model ID
            model_id = profile_arn

            # Determine model capabilities from underlying models
            underlying_models = profile_info.get("models", [])
            model_info = None

            if underlying_models:
                first_model_arn = underlying_models[0].get("modelArn", "")
                # Extract model ID from ARN
                if "foundation-model/" in first_model_arn:
                    underlying_model_id = first_model_arn.split("foundation-model/")[1]
                    model_info = BedrockLargeLanguageModel._find_model_info(underlying_model_id)
                    if model_info:
                        # Use the inference profile ARN but with underlying model capabilities
                        model_info = model_info.copy()
                        model_info["model"] = model_id  # Use inference profile ARN for actual API call
                        model_info["underlying_model_id"] = underlying_model_id  # Store underlying model ID for cache support
                        return model_info
            if not model_info:
                return {
                    "model": model_id,
                    "support_system_prompts": True,
                    "support_tool_use": True
                }
        else:
            # Use traditional model ID resolution
            model_name = model_parameters.get('model_name')
            model_id = model_ids.get_model_id(model, model_name)

            # Store model_name in credentials for pricing calculation
            if 'model_parameters' not in credentials:
                credentials['model_parameters'] = {}
            credentials['model_parameters']['model_name'] = model_name

            # Get region prefix for model ID construction
            region_name = credentials['aws_region']
            region_prefix = None
            cross_region = model_parameters.pop('cross-region', 'disabled')

            if model_ids.is_claude5_model(model_id):
                # Claude 5 models are profile-only (us./global.) — dedicated
                # resolution that bypasses the legacy whitelist. See model_ids.
                try:
                    model_id = model_ids.resolve_claude5_profile_id(model_id, cross_region, region_name)
                except ValueError as e:
                    raise InvokeError(str(e))
            elif cross_region == 'japan':
                # Japan-only geographic profile (jp.) — keeps inference inside
                # Japan for data-residency requirements. Resolved separately so
                # the geographic mapping (Tokyo -> apac) stays untouched.
                try:
                    model_id = model_ids.resolve_japan_profile_id(model_id, region_name)
                except ValueError as e:
                    raise InvokeError(str(e))
            elif model_ids.is_claude45_model(model_id):
                # 4.5-generation models are profile-only too (us./eu./global.,
                # no apac.) but never got the Claude 5 treatment. See model_ids.
                try:
                    model_id = model_ids.resolve_claude45_profile_id(model_id, cross_region, region_name)
                except ValueError as e:
                    raise InvokeError(str(e))
            elif cross_region in ('geographic', 'global'):
                # Cross-region inference enabled
                prefer_global = (cross_region == 'global')
                region_prefix = model_ids.get_region_area(region_name, prefer_global=prefer_global)

                if not region_prefix:
                    raise InvokeError(f'Failed to get cross-region inference prefix for region {region_name}')

                if not model_ids.is_support_cross_region(model_id):
                    raise InvokeError(f"Model {model_id} doesn't support cross-region inference")

                model_id = "{}.{}".format(region_prefix, model_id)


            model_info = BedrockLargeLanguageModel._find_model_info(model_id)
            if model_info:
                model_info["model"] = model_id
                return model_info

            return None

    def _generate_with_converse(
        self,
        model_info: dict,
        credentials: dict,
        prompt_messages: list[PromptMessage],
        model_parameters: dict,
        stop: Optional[list[str]] = None,
        stream: bool = True,
        user: Optional[str] = None,
        tools: Optional[list[PromptMessageTool]] = None,
        model: Optional[str] = None,
    ) -> Union[LLMResult, Generator]:
        """
        Invoke large language model with converse API

        :param model_info: model information
        :param credentials: model credentials
        :param prompt_messages: prompt messages
        :param model_parameters: model parameters
        :param stop: stop words
        :param stream: is stream response
        :return: full response or stream response chunk generator result
        """
        bedrock_client = get_bedrock_client("bedrock-runtime", credentials)

        # Get cache checkpoint settings from model parameters
        # Log the incoming parameters for debugging
        # The default for 'system_cache_checkpoint' is now set to False (was previously True).
        # This change ensures that cache checkpoints are only enabled if explicitly set by the user in the UI.
        # This prevents unintended caching behavior and aligns with updated UI settings where the default is unchecked.
        system_cache_checkpoint = model_parameters.pop("system_cache_checkpoint", False)
        latest_two_messages_cache_checkpoint = model_parameters.pop("latest_two_messages_cache_checkpoint", False)
        logger.info(f"---cache_checkpoints--- system: {system_cache_checkpoint}, penultimate: {latest_two_messages_cache_checkpoint}")

        # Claude 5 refusal fallback (pop BEFORE parameter conversion)
        refusal_fallback = model_parameters.pop("refusal_fallback", True)
        is_claude5_direct = model_ids.is_claude5_profile_id(model_info["model"])
        is_claude5 = is_claude5_direct or model_ids.is_claude5_profile_id(
            model_info.get("underlying_model_id", "")
        )
        can_refusal_fallback = refusal_fallback and is_claude5_direct

        model_id = model_info["model"]
        logger.debug(f"Model: {model_id}, Cache checkpoints - System: {system_cache_checkpoint}, Penultimate: {latest_two_messages_cache_checkpoint}")

        # Enable cache if either checkpoint is enabled
        # For inference profiles, use underlying model ID for cache support check
        cache_check_model_id = model_info.get("underlying_model_id", model_id)
        cache_supported = is_cache_supported(cache_check_model_id)
        logger.debug(f"Model: {model_id}, Underlying: {cache_check_model_id}, Cache supported: {cache_supported}")
        if cache_supported == False:
            system_cache_checkpoint = False
            latest_two_messages_cache_checkpoint = False

        # Convert messages with cache points if enabled
        # For inference profiles, use underlying model ID for cache configuration
        cache_config_model_id = model_info.get("underlying_model_id", model_id)
        system, prompt_message_dicts = self._convert_converse_prompt_messages(
            prompt_messages,
            model_id=cache_config_model_id,
            system_cache_checkpoint=system_cache_checkpoint,
            latest_two_messages_cache_checkpoint=latest_two_messages_cache_checkpoint
        )
        # Haiku 5.5 uses adaptive thinking by default. Saved legacy
        # sampling and token-budget controls must not reach Converse.
        underlying_id = model_info.get("underlying_model_id", model_id)
        if model_ids.strip_profile_prefix(underlying_id) == "anthropic.claude-haiku-5-5":
            model_parameters = {
                key: value for key, value in model_parameters.items()
                if key not in {"temperature", "top_p", "top_k", "reasoning_type", "reasoning_budget"}
            }
        inference_config, additional_model_fields = self._convert_converse_api_model_parameters(model_parameters, stop)

        parameters = {
            "modelId": model_info["model"],
            "messages": prompt_message_dicts,
            "inferenceConfig": inference_config,
            "additionalModelRequestFields": additional_model_fields,
        }

        if is_claude5_direct:
            parameters["additionalModelResponseFieldPaths"] = self.CLAUDE5_RESPONSE_FIELD_PATHS

        # Bedrock native Structured Outputs via Converse API outputConfig.
        # When a user-defined JSON schema is provided (from Dify's structured output UI),
        # we inject it into the Converse API's outputConfig.textFormat parameter.
        # Bedrock uses constrained decoding to guarantee the response conforms to the schema.
        # Requires boto3 >= 1.42.42.
        # See: https://docs.aws.amazon.com/bedrock/latest/userguide/structured-output.html
        structured_schema = model_parameters.pop("_structured_output_schema", None)
        if structured_schema:
            if isinstance(structured_schema, str):
                schema_dict = json.loads(structured_schema)
            else:
                schema_dict = structured_schema
            # Dify wraps the user schema as {"schema": {...}, "name": "llm_response"}
            parameters["outputConfig"] = {
                "textFormat": {
                    "type": "json_schema",
                    "structure": {
                        "jsonSchema": {
                            "schema": json.dumps(schema_dict.get("schema", schema_dict)),
                            "name": schema_dict.get("name", "response"),
                        }
                    }
                }
            }

        if model_info["support_system_prompts"] and system and len(system) > 0:
            parameters["system"] = system

        # Check if message history contains tool-related content
        # AWS Bedrock requires toolConfig when messages contain toolUse or toolResult blocks
        has_tool_content_in_messages = False
        if model_info["support_tool_use"]:
            for msg in prompt_messages:
                if isinstance(msg, AssistantPromptMessage) and msg.tool_calls:
                    has_tool_content_in_messages = True
                    break
                if isinstance(msg, ToolPromptMessage):
                    has_tool_content_in_messages = True
                    break

        # Add toolConfig based on tools and message history
        if model_info["support_tool_use"]:
            if tools:
                # Normal case: tools provided
                parameters["toolConfig"] = self._convert_converse_tool_config(tools=tools)
            elif has_tool_content_in_messages:
                # WORKAROUND for Dify Agent issue:
                # In the last iteration, Dify sets tools=[] but messages contain tool history
                # AWS Bedrock requires toolConfig.tools to have at least 1 element
                # Create a placeholder tool that LLM won't call, allowing agent to finish gracefully
                logger.info(
                    "Message history contains tool calls but no tools provided. "
                    "Creating placeholder tool to satisfy AWS Bedrock API requirements. "
                    "This prevents the agent from making further tool calls."
                )
                placeholder_tool = PromptMessageTool(
                    name="__no_more_tools_available__",
                    description="This is a placeholder tool. No more tools are available for this conversation. Please provide a final answer based on the information already gathered.",
                    parameters={
                        "type": "object",
                        "properties": {},
                        "required": []
                    }
                )
                parameters["toolConfig"] = self._convert_converse_tool_config(tools=[placeholder_tool])

        # Optional: attach Dify app_id as Bedrock requestMetadata for CloudWatch logs.
        # Default disabled; opt-in via the enable_request_metadata credential.
        from ._metadata import apply_dify_request_metadata_if_enabled

        apply_dify_request_metadata_if_enabled(parameters, credentials)
        try:
            # for issue #10976
            conversations_list = parameters["messages"]
            # if two consecutive user messages found, combine them into one message
            for i in range(len(conversations_list) - 2, -1, -1):
                if conversations_list[i]["role"] == conversations_list[i + 1]["role"]:
                    conversations_list[i]["content"].extend(conversations_list.pop(i + 1)["content"])

            if stream:
                response = bedrock_client.converse_stream(**parameters)
                stream_gen = self._handle_converse_stream_response(
                    model_info["model"], credentials, response, prompt_messages
                )
                if is_claude5:
                    fallback_factory = None
                    if can_refusal_fallback:
                        def fallback_factory():
                            fb_params, fb_credentials, fb_id = self._claude5_fallback_call_inputs(
                                parameters, credentials
                            )
                            # [ADV] runs during generator iteration, outside this
                            # method's try/except — map ClientError here too
                            try:
                                fb_response = bedrock_client.converse_stream(**fb_params)
                            except ClientError as ex:
                                error_code = ex.response["Error"]["Code"]
                                raise self._map_client_to_invoke_error(
                                    error_code, f"{error_code}: {ex.response['Error']['Message']}"
                                )
                            except Exception as ex:
                                # Runs at stream-iteration time, outside the SDK's
                                # _transform_invoke_error wrapper — normalize non-API
                                # failures (network, endpoint) to InvokeError, matching
                                # what the wrapper produces for the primary call.
                                raise InvokeError(str(ex))
                            return self._handle_converse_stream_response(
                                fb_id, fb_credentials, fb_response, prompt_messages
                            )

                    return self._wrap_claude5_stream(
                        stream_gen, fallback_factory, parameters["modelId"]
                    )
                return stream_gen
            else:
                logger.info(f"converse: {parameters}")
                response = bedrock_client.converse(**parameters)

                # Claude 5: safety-classifier block (content_filtered / stop_details)
                if is_claude5 and self._is_claude5_refusal(
                    response.get("stopReason"), response.get("additionalModelResponseFields")
                ):
                    detail = self._extract_refusal_detail(response)
                    if can_refusal_fallback:
                        fb_params, fb_credentials, fallback_model_id = (
                            self._claude5_fallback_call_inputs(parameters, credentials)
                        )
                        logger.warning(
                            f"[REFUSAL FALLBACK] {parameters['modelId']} refused ({detail}); "
                            f"retrying with {fallback_model_id}"
                        )
                        response = bedrock_client.converse(**fb_params)
                        # [ADV] hand off with fallback identity so pricing/model
                        # reporting reflect Opus 4.8, not the refused Claude 5 model
                        return self._handle_converse_response(
                            fallback_model_id, fb_credentials, response, prompt_messages
                        )
                    raise self._claude5_refusal_error(
                        parameters["modelId"], detail, fallback_attempted=False
                    )

                # Log cache usage metrics if available
                if "usage" in response:
                    # Extract token usage
                    input_tokens = response["usage"].get("inputTokens", 0)
                    output_tokens = response["usage"].get("outputTokens", 0)

                    # Extract cache metrics if available
                    cache_read_tokens = response["usage"].get("cacheReadInputTokens", 0)
                    cache_write_tokens = response["usage"].get("cacheWriteInputTokens", 0)

                    # Always log the metrics for debugging
                    logger.info(f"[CACHE METRICS] Model: {model_id}, Read: {cache_read_tokens} tokens, Write: {cache_write_tokens} tokens")

                    # Print the full response usage for debugging

                    # Log cache usage if any tokens were read or written
                    if cache_read_tokens > 0 or cache_write_tokens > 0:
                        logger.info(f"Cache metrics - Model: {model_id}, Read: {cache_read_tokens} tokens, Write: {cache_write_tokens} tokens")
                        # If tokens were read from cache, log the savings
                        if cache_read_tokens > 0:
                            logger.debug(f"[CACHE HIT] {cache_read_tokens} tokens read from cache")
                        elif cache_write_tokens > 0:
                            logger.debug(f"[CACHE WRITE] {cache_write_tokens} tokens written to cache")
                else:
                    # Log if usage data is missing
                    logger.warning(f"[WARNING] No usage data in response")
                    logger.warning(f"No usage data in response")

                return self._handle_converse_response(model_info["model"], credentials, response, prompt_messages)
        except ClientError as ex:
            error_code = ex.response["Error"]["Code"]
            error_message = ex.response["Error"]["Message"]
            full_error_msg = f"{error_code}: {error_message}"
            # Fable 5 requires account-level data-retention opt-in; surface
            # actionable guidance instead of the raw ValidationException.
            if is_claude5 and error_message and any(
                kw in error_message.lower()
                for kw in ("retention", "provider_data_share", "data sharing", "data share")
            ):
                raise InvokeBadRequestError(
                    f"{full_error_msg}\n"
                    "Claude Fable 5 requires opting in to provider data sharing: set your "
                    "account's data retention mode to 'provider_data_share' via the Bedrock "
                    "Data Retention API (no console UI at launch). See the Data Retention "
                    "section of the model card: https://docs.aws.amazon.com/bedrock/latest/"
                    "userguide/model-card-anthropic-claude-fable-5.html . "
                    "The Dify plugin does not change account settings."
                )
            raise self._map_client_to_invoke_error(error_code, full_error_msg)
        except (EndpointConnectionError, NoRegionError, ServiceNotInRegionError) as ex:
            raise InvokeConnectionError(str(ex))

        except UnknownServiceError as ex:
            raise InvokeServerUnavailableError(str(ex))

        except InvokeError:
            raise
        except Exception:
            # Real bug — log the full traceback at ERROR level and let
            # the original exception type propagate so the caller sees
            # the root cause instead of a generic InvokeError wrapper.
            # The previous bare `except Exception as ex: raise InvokeError(...)`
            # hid undefined-name and similar bugs (same anti-pattern that
            # PRs #3565 / #3654 fixed in `_generate` and `_invoke`).
            logger.exception(f"Failed to invoke converse model {model_info['model']}")
            raise

    def _handle_converse_response(
        self, model: str, credentials: dict, response: dict, prompt_messages: list[PromptMessage]
    ) -> LLMResult:
        """
        Handle llm chat response

        :param model: model name
        :param credentials: credentials
        :param response: response
        :param prompt_messages: prompt messages
        :return: full response chunk generator result
        """
        response_content = response["output"]["message"]["content"]
        # Adaptive-thinking models may return reasoningContent blocks in
        # non-streaming responses; fold them into <think> text (mirrors the
        # streaming handler) instead of crashing on unknown block shapes.
        response_content, reasoning_prefix = self._fold_reasoning_content(response_content)
        # transform assistant message to prompt message
        if response["stopReason"] == "tool_use":
            tool_calls = []
            text, tool_use = self._extract_tool_use(response_content)

            tool_call = AssistantPromptMessage.ToolCall(
                id=tool_use["toolUseId"],
                type="function",
                function=AssistantPromptMessage.ToolCall.ToolCallFunction(
                    name=tool_use["name"], arguments=json.dumps(tool_use["input"])
                ),
            )
            tool_calls.append(tool_call)

            assistant_prompt_message = AssistantPromptMessage(content=reasoning_prefix + text, tool_calls=tool_calls)
        else:
            # A reasoning-only Converse response (e.g. max_tokens exhausted during
            # the thinking phase) leaves the filtered list empty; guard the index
            # so we surface the folded <think> prefix instead of an IndexError.
            text = response_content[0]["text"] if response_content else ""
            assistant_prompt_message = AssistantPromptMessage(content=reasoning_prefix + text)

        # calculate num tokens
        if response["usage"]:
            # transform usage
            prompt_tokens = response["usage"]["inputTokens"]
            completion_tokens = response["usage"]["outputTokens"]

            # Log cache metrics if available
            cache_read_tokens = response["usage"].get("cacheReadInputTokens", 0)
            cache_write_tokens = response["usage"].get("cacheWriteInputTokens", 0)

            if cache_read_tokens > 0 or cache_write_tokens > 0:
                logger.info(f"Cache metrics - Model: {model}, Read: {cache_read_tokens} tokens, Write: {cache_write_tokens} tokens")
                # If tokens were read from cache, log the savings
                if cache_read_tokens > 0:
                    logger.info(f"Cache hit detected - {cache_read_tokens} tokens read from cache")
        else:
            # calculate num tokens
            prompt_tokens = self.get_num_tokens(model, credentials, prompt_messages)
            completion_tokens = self.get_num_tokens(model, credentials, [assistant_prompt_message])

        # transform usage
        usage = self._calc_response_usage(model, credentials, prompt_tokens, completion_tokens)

        result = LLMResult(
            model=model,
            prompt_messages=prompt_messages,
            message=assistant_prompt_message,
            usage=usage,
        )
        return result

    def _extract_tool_use(self, content: dict) -> tuple[str, dict]:
        tool_use = {}
        text = ""
        for item in content:
            if "toolUse" in item:
                tool_use = item["toolUse"]
            elif "text" in item:
                text = item["text"]
            else:
                raise ValueError(f"Got unknown item: {item}")
        return text, tool_use

    def _handle_converse_stream_response(
        self,
        model: str,
        credentials: dict,
        response: dict,
        prompt_messages: list[PromptMessage],
    ) -> Generator:
        """
        Handle llm chat stream response

        :param model: model name
        :param credentials: credentials
        :param response: response
        :param prompt_messages: prompt messages
        :return: full response or stream response chunk generator result
        """

        try:
            full_assistant_content = ""
            return_model = model
            input_tokens = 0
            output_tokens = 0
            finish_reason = None
            index = 0
            tool_calls: list[AssistantPromptMessage.ToolCall] = []
            tool_use = {}
            reasoning_header_added = False
            reasoning_tailer_added = False

            for chunk in response["stream"]:
                if "messageStart" in chunk:
                    return_model = model
                elif "messageStop" in chunk:
                    finish_reason = chunk["messageStop"]["stopReason"]
                elif "contentBlockStart" in chunk:
                    tool = chunk["contentBlockStart"]["start"]["toolUse"]
                    tool_use["toolUseId"] = tool["toolUseId"]
                    tool_use["name"] = tool["name"]
                elif "metadata" in chunk:
                    # Safely extract usage data with proper error handling
                    if "usage" in chunk["metadata"]:
                        input_tokens = chunk["metadata"]["usage"].get("inputTokens", 0)
                        output_tokens = chunk["metadata"]["usage"].get("outputTokens", 0)

                        # Extract cache metrics if available
                        cache_read_tokens = chunk["metadata"]["usage"].get("cacheReadInputTokens", 0)
                        cache_write_tokens = chunk["metadata"]["usage"].get("cacheWriteInputTokens", 0)

                        # Always log the metrics for debugging
                        logger.info(f"[STREAM CACHE METRICS] Model: {model}, Read: {cache_read_tokens} tokens, Write: {cache_write_tokens} tokens")

                        # Print the full usage data for debugging

                        # Log cache usage if any tokens were read or written
                        if cache_read_tokens > 0 or cache_write_tokens > 0:
                            logger.info(f"Cache metrics - Model: {model}, Read: {cache_read_tokens} tokens, Write: {cache_write_tokens} tokens")
                            # If tokens were read from cache, log the savings
                            if cache_read_tokens > 0:
                                logger.debug(f"[STREAM CACHE HIT] {cache_read_tokens} tokens read from cache")
                            elif cache_write_tokens > 0:
                                logger.debug(f"[STREAM CACHE WRITE] {cache_write_tokens} tokens written to cache")
                    else:
                        # Log if usage data is missing
                        logger.warning(f"[STREAM WARNING] No usage data found in metadata chunk")

                    usage = self._calc_response_usage(model, credentials, input_tokens, output_tokens)
                    yield LLMResultChunk(
                        model=return_model,
                        prompt_messages=prompt_messages,
                        delta=LLMResultChunkDelta(
                            index=index,
                            message=AssistantPromptMessage(content="", tool_calls=tool_calls),
                            finish_reason=finish_reason,
                            usage=usage,
                        ),
                    )
                elif "contentBlockDelta" in chunk:
                    delta = chunk["contentBlockDelta"]["delta"]
                    if "reasoningContent" in delta:
                        formatted_reasoning = ''
                        if "text" in delta["reasoningContent"]:
                            # Get reasoning content text
                            reasoning_text = delta["reasoningContent"]["text"] or ""

                            if reasoning_text:
                                # start point of reasoningContent
                                if not reasoning_header_added:
                                    formatted_reasoning = "<think>\n" + reasoning_text
                                    reasoning_header_added = True
                                else:
                                    formatted_reasoning = reasoning_text

                        if not formatted_reasoning:
                            continue

                        # Update complete content, although it may not be needed here, but maintains code consistency
                        full_assistant_content += formatted_reasoning

                        assistant_prompt_message = AssistantPromptMessage(
                            content=formatted_reasoning
                        )
                        index = chunk["contentBlockDelta"]["contentBlockIndex"]
                        yield LLMResultChunk(
                            model=model,
                            prompt_messages=prompt_messages,
                            delta=LLMResultChunkDelta(
                                index=index + 1,
                                message=assistant_prompt_message,
                            ),
                        )
                    elif "text" in delta and delta["text"]:
                        text = delta["text"]

                        full_assistant_content += text

                        assistant_prompt_message = AssistantPromptMessage(
                            content=text or "",
                        )
                        index = chunk["contentBlockDelta"]["contentBlockIndex"]
                        yield LLMResultChunk(
                            model=model,
                            prompt_messages=prompt_messages,
                            delta=LLMResultChunkDelta(
                                index=index + 1,
                                message=assistant_prompt_message,
                            ),
                        )
                    elif "toolUse" in delta:
                        if "input" not in tool_use:
                            tool_use["input"] = ""
                        tool_use["input"] += delta["toolUse"]["input"]
                elif "contentBlockStop" in chunk:
                    # If reasoning was started but never completed (no text content followed)
                    # we need to close the thinking tag
                    if reasoning_tailer_added is False and full_assistant_content.startswith("<think>"):
                        assistant_prompt_message = AssistantPromptMessage(
                            content="\n</think>"
                        )
                        full_assistant_content += "\n</think>"
                        reasoning_tailer_added = True
                        index += 1
                        yield LLMResultChunk(
                            model=model,
                            prompt_messages=prompt_messages,
                            delta=LLMResultChunkDelta(
                                index=index + 1,
                                message=assistant_prompt_message,
                            ),
                        )

                    if "input" in tool_use:
                        tool_call = AssistantPromptMessage.ToolCall(
                            id=tool_use["toolUseId"],
                            type="function",
                            function=AssistantPromptMessage.ToolCall.ToolCallFunction(
                                name=tool_use["name"], arguments=tool_use["input"]
                            ),
                        )
                        tool_calls.append(tool_call)
                        tool_use = {}

        except Exception as ex:
            raise InvokeError(str(ex))

    def _convert_converse_api_model_parameters(
        self, model_parameters: dict, stop: Optional[list[str]] = None
    ) -> tuple[dict, dict]:
        inference_config = {}
        additional_model_fields = {}
        if "max_tokens" in model_parameters:
            inference_config["maxTokens"] = model_parameters["max_tokens"]
        elif "max_new_tokens" in model_parameters:
            inference_config["maxTokens"] = model_parameters["max_new_tokens"]

        if "temperature" in model_parameters:
            inference_config["temperature"] = model_parameters["temperature"]

        if "top_p" in model_parameters:
            inference_config["topP"] = model_parameters["top_p"]

        if stop:
            inference_config["stopSequences"] = stop

        if "top_k" in model_parameters:
            additional_model_fields["top_k"] = model_parameters["top_k"]

        if "anthropic_beta" in model_parameters:
            additional_model_fields["anthropic_beta"] = list(map(lambda v:v.strip(), model_parameters["anthropic_beta"].strip().split(",")))

        # Claude 5 generation models (Sonnet 5 / Fable 5): adaptive thinking is
        # always on; depth is controlled by `effort` (replaces budget_tokens).
        # Only the 'anthropic claude 5' family yaml exposes this parameter.
        # `thinking_display` ("omitted" by default on Claude 5): "summarized"
        # streams reasoning summaries so long thinking does not leave the
        # connection idle. It is only read here and never forwarded as-is.
        thinking_display_summarized = model_parameters.get("thinking_display") == "summarized"
        claude5_thinking = "effort" in model_parameters or thinking_display_summarized
        if claude5_thinking:
            additional_model_fields["thinking"] = {"type": "adaptive"}
            if thinking_display_summarized:
                additional_model_fields["thinking"]["display"] = "summarized"
            if "effort" in model_parameters:
                additional_model_fields["output_config"] = {"effort": model_parameters["effort"]}
            # Claude 5 rejects non-default sampling params. The family yaml does
            # not expose them, but drop any that reach here through callers that
            # bypass the SDK's parameter-rule filtering (e.g. direct _invoke).
            inference_config.pop("temperature", None)
            inference_config.pop("topP", None)
            additional_model_fields.pop("top_k", None)

        # process reasoning related parameters, construct nested reasoning_config structure
        if "reasoning_type" in model_parameters and not claude5_thinking:
            reasoning_type = model_parameters["reasoning_type"]
            if reasoning_type:
                reasoning_config = {
                    "type": "enabled"
                }
                # set budget_tokens, ensure at least 1024
                budget_tokens = 1024
                if "reasoning_budget" in model_parameters:
                    budget_tokens = max(1024, model_parameters["reasoning_budget"])
                # make sure budget_tokens is less than max_tokens
                if "max_tokens" in model_parameters:
                    budget_tokens = min(budget_tokens, model_parameters["max_tokens"] - 1)
                    reasoning_config["budget_tokens"] = budget_tokens
                additional_model_fields["reasoning_config"] = reasoning_config
                inference_config["temperature"] = 1
                if "topP" in inference_config:
                    del inference_config["topP"]

        return inference_config, additional_model_fields

    def _convert_converse_prompt_messages(self, prompt_messages: list[PromptMessage], model_id: str = None,
        system_cache_checkpoint: bool = True, latest_two_messages_cache_checkpoint: bool = False) -> tuple[list, list[dict]]:
        """
        Convert prompt messages to dict list and system
        Add cache points for supported models when enable_cache is True

        :param prompt_messages: List of prompt messages to convert
        :param model_id: Model ID to check for cache support
        :param system_cache_checkpoint: Whether to add cache checkpoint to system message
        :param latest_two_messages_cache_checkpoint: Whether to add cache checkpoint to the latest two user messages
        :return: Tuple of system messages and prompt message dicts
        """
        system = []
        prompt_message_dicts = []

        # Check if model supports caching
        cache_config = get_cache_config(model_id)

        # Process system messages first
        system_messages = [msg for msg in prompt_messages if isinstance(msg, SystemPromptMessage)]
        other_messages = [msg for msg in prompt_messages if not isinstance(msg, SystemPromptMessage)]

        # Add system messages
        for message in system_messages:
            message.content = message.content.strip()
            # Bedrock Converse rejects system blocks whose text is shorter than
            # one character, so skip system messages that are empty after
            # stripping (e.g. an empty drive/skill prefix prompt).
            if not message.content:
                continue
            system.append({"text": message.content})

            # Add cache point to system if it's not empty and caching is supported for system field
        # and system_cache_checkpoint is enabled
        if system and cache_config and "system" in cache_config["supported_fields"] and system_cache_checkpoint:
            system.append({"cachePoint": {"type": "default"}})
            logger.debug(f"Added cache point to system messages for model: {model_id}")

            # Process other messages
        for message in other_messages:
            message_dict = self._convert_prompt_message_to_dict(message)
            prompt_message_dicts.append(message_dict)

            # Only add cache point to messages if supported and latest_two_messages_cache_checkpoint is enabled
        if cache_config and "messages" in cache_config["supported_fields"] and latest_two_messages_cache_checkpoint:
            # Find all user messages
            user_message_indices = [i for i, msg in enumerate(prompt_message_dicts) if msg["role"] in ["user"]]

            # Add cache point to available user messages (up to the latest two)
            if len(user_message_indices) > 0:
                # Get indices for the latest messages (either one or two depending on availability)
                indices_to_cache = user_message_indices[-min(2, len(user_message_indices)):]
                logger.debug(f"indices_to_cache is {indices_to_cache}")
                for idx in indices_to_cache:
                    message = prompt_message_dicts[idx]
                    logger.debug(f"current idx is {idx}")

                    # Check if content is a list
                    if isinstance(message["content"], list):
                        # Add cache point to the content array
                        message["content"].append({"cachePoint": {"type": "default"}})
                        logger.debug(f"Added cache point to user message content list at index {idx} for model: {model_id}")
                    else:
                        # If content is not a list, convert it to a list with the original content and add cache point
                        original_content = message["content"]
                        message["content"] = [{"text": original_content}, {"cachePoint": {"type": "default"}}]
                        logger.debug(f"Converted user message content to list and added cache point at index {idx} for model: {model_id}")

                    prompt_message_dicts[idx] = message

        return system, prompt_message_dicts

    def _convert_converse_tool_config(self, tools: Optional[list[PromptMessageTool]] = None) -> dict:
        tool_config = {}
        configs = []
        if tools:
            for tool in tools:
                # Bedrock Converse rejects toolSpec.description shorter than
                # one character, so fall back to the tool name when the
                # description is missing or empty (e.g. Dify's shell_* tools).
                description = (tool.description or "").strip() or tool.name
                configs.append(
                    {
                        "toolSpec": {
                            "name": tool.name,
                            "description": description,
                            "inputSchema": {"json": tool.parameters},
                        }
                    }
                )
            tool_config["tools"] = configs
            return tool_config

    def _convert_prompt_message_to_dict(self, message: PromptMessage) -> dict:
        """
        Convert PromptMessage to dict
        """
        if isinstance(message, UserPromptMessage):
            message = cast(UserPromptMessage, message)
            if isinstance(message.content, str):
                message_dict = {"role": "user", "content": [{"text": message.content}]}
            else:
                sub_messages = []
                for idx, message_content in enumerate(message.content):
                    if message_content.type == PromptMessageContentType.TEXT:
                        message_content = cast(TextPromptMessageContent, message_content)
                        sub_message_dict = {"text": message_content.data}
                        sub_messages.append(sub_message_dict)
                    elif message_content.type == PromptMessageContentType.IMAGE:
                        message_content = cast(ImagePromptMessageContent, message_content)
                        data_split = message_content.data.split(";base64,")
                        mime_type = data_split[0].replace("data:", "")
                        base64_data = data_split[1]
                        image_content = base64.b64decode(base64_data)

                        if mime_type not in {"image/jpeg", "image/png", "image/gif", "image/webp"}:
                            raise ValueError(
                                f"Unsupported image type {mime_type}, "
                                f"only support image/jpeg, image/png, image/gif, and image/webp"
                            )

                        sub_message_dict = {
                            "image": {"format": mime_type.replace("image/", ""), "source": {"bytes": image_content}}
                        }
                        sub_messages.append(sub_message_dict)
                    elif message_content.type == PromptMessageContentType.DOCUMENT:
                        message_content = cast(DocumentPromptMessageContent, message_content)
                        doc_bytes = base64.b64decode(message_content.base64_data)
                        mime_type = message_content.mime_type

                        SUPPORTED_DOC_MIME_TYPES = ["application/pdf"]
                        if mime_type not in SUPPORTED_DOC_MIME_TYPES:
                            raise ValueError(
                                f"Unsupported document type {mime_type}, "
                                f"only support application/pdf"
                            )

                        sub_message_dict = {
                            "document": {"format": mime_type.replace("application/", ""), "name": f"pdf-{idx}", "source": {"bytes": doc_bytes}}
                        }
                        sub_messages.append(sub_message_dict)

                message_dict = {"role": "user", "content": sub_messages}
        elif isinstance(message, AssistantPromptMessage):
            message = cast(AssistantPromptMessage, message)
            message_dict = {
                "role" : "assistant",
                "content": []
            }

            if message.tool_calls:
                for tool_use in message.tool_calls:
                    message_dict["content"].append({
                        "toolUse": {
                            "toolUseId": tool_use.id,
                            "name": tool_use.function.name,
                            "input": json.loads(tool_use.function.arguments),
                        }
                    })
            else:
                content = (
                    self._strip_think_tags(message.content)
                    if isinstance(message.content, str)
                    else message.content
                )
                message_dict = {"role": "assistant", "content": [{"text": content}]}
        elif isinstance(message, SystemPromptMessage):
            message = cast(SystemPromptMessage, message)
            message_dict = [{"text": message.content}]
        elif isinstance(message, ToolPromptMessage):
            message = cast(ToolPromptMessage, message)
            message_dict = {
                "role": "user",
                "content": [
                    {
                        "toolResult": {
                            "toolUseId": message.tool_call_id,
                            "content": [{"json": {"text": message.content}}],
                        }
                    }
                ],
            }
        else:
            raise ValueError(f"Got unknown type {message}")
        return message_dict

    def get_num_tokens(
        self,
        model: str,
        credentials: dict,
        prompt_messages: list[PromptMessage] | str,
        tools: Optional[list[PromptMessageTool]] = None,
    ) -> int:
        """
        Get number of tokens for given prompt messages

        :param model: model name
        :param credentials: model credentials
        :param prompt_messages: prompt messages or message string
        :param tools: tools for tool calling
        :return:md = genai.GenerativeModel(model)
        """
        model_parts = model.split(".")

        prefix = ""
        model_name = ""
        if model.startswith('us.') or model.startswith('eu.'):
            if len(model_parts) >= 3:
                prefix = model_parts[1]
                model_name = model_parts[2]
        else:
            if len(model_parts) >= 2:
                prefix = model_parts[0]
                model_name = model_parts[1]

        if isinstance(prompt_messages, str):
            prompt = prompt_messages
        else:
            prompt = self._convert_messages_to_prompt(prompt_messages, prefix, model_name)

        return self._get_num_tokens_by_gpt2(prompt)

    def get_customizable_model_schema(self, model: str, credentials: dict) -> Optional[AIModelEntity]:
        """
        Get customizable model schema for inference profiles

        :param model: model name
        :param credentials: model credentials
        :return: AIModelEntity
        """
        inference_profile_id = credentials.get("inference_profile_id")
        if inference_profile_id:
            try:
                # Get inference profile info from AWS directly
                profile_info = get_inference_profile_info(inference_profile_id, credentials)

                # Extract model name from profile
                profile_name = profile_info.get("inferenceProfileName", model)
                context_length = int(credentials.get("context_length", 4096))

                # Find matching predefined model based on underlying model ARN
                default_pricing = None
                matched_features = []
                matched_parameter_rules = []
                matched_model_properties = {
                    "mode": LLMMode.CHAT,
                    "context_size": context_length,
                }
                underlying_models = profile_info.get("models", [])

                if underlying_models:
                    first_model_arn = underlying_models[0].get("modelArn", "")
                    if "foundation-model/" in first_model_arn:
                        underlying_model_id = first_model_arn.split("foundation-model/")[1]
                        model_schemas = self.predefined_models()

                        # Try to get model-specific pricing based on the underlying model ID
                        # Map model ID to model name for pricing lookup
                        model_name_for_pricing = self._map_model_id_to_name(underlying_model_id)

                        # First try to find individual model schema for pricing
                        if model_name_for_pricing:
                            individual_pricing = self._get_model_specific_pricing("", model_name_for_pricing, model_schemas)
                            if individual_pricing:
                                default_pricing = individual_pricing

                        # Then find matching schema for features and parameters
                        for model_schema in model_schemas:
                            if self._model_id_matches_schema(underlying_model_id, model_schema):
                                # Use individual pricing if found, otherwise fall back to schema pricing
                                if not default_pricing:
                                    default_pricing = model_schema.pricing

                                matched_features = model_schema.features or []
                                # Extract allowed parameters from model schema, excluding model_name since it's determined by inference profile
                                matched_parameter_rules = self._get_inference_profile_parameter_rules(model_schema, underlying_model_id)
                                if model_schema.model_properties:
                                    matched_model_properties.update(model_schema.model_properties)
                                    # Override context_size with user-specified value
                                    matched_model_properties["context_size"] = context_length
                                break

                # Fallback to first predefined model pricing if no match found
                if not default_pricing:
                    model_schemas = self.predefined_models()
                    if model_schemas:
                        default_pricing = model_schemas[0].pricing

                # Use the user-provided model name exactly as entered
                # Create custom model entity based on inference profile
                return AIModelEntity(
                    model=model,
                    label=I18nObject(en_us=model),
                    model_type=ModelType.LLM,
                    features=matched_features,
                    fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
                    model_properties=matched_model_properties,
                    parameter_rules=matched_parameter_rules,
                    pricing=default_pricing
                )
            except Exception as e:
                logger.error(f"Failed to get inference profile schema: {str(e)}")
                # Create fallback custom model entity with inference profile name
                context_length = int(credentials.get("context_length", 4096))
                model_schemas = self.predefined_models()
                default_pricing = model_schemas[0].pricing if model_schemas else None
                # For fallback, extract parameters from first model schema
                fallback_parameter_rules = []
                if model_schemas:
                    # For fallback, we don't have underlying_model_id, so pass None to get all params except model_name
                    fallback_parameter_rules = self._get_inference_profile_parameter_rules(model_schemas[0], None)
                fallback_features = model_schemas[0].features if model_schemas else []
                fallback_model_properties = {
                    "mode": LLMMode.CHAT,
                    "context_size": context_length,
                }
                # Use first model's properties as fallback, but keep user-specified context_size
                if model_schemas and model_schemas[0].model_properties:
                    fallback_model_properties.update(model_schemas[0].model_properties)
                    fallback_model_properties["context_size"] = context_length

                return AIModelEntity(
                    model=model,
                    label=I18nObject(en_us=model),
                    model_type=ModelType.LLM,
                    features=fallback_features,
                    fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
                    model_properties=fallback_model_properties,
                    parameter_rules=fallback_parameter_rules,
                    pricing=default_pricing
                )

        # This should not be reached for inference profile models, but keep as final fallback
        return None


    def validate_credentials(self, model: str, credentials: dict) -> None:
        """
        Validate model credentials

        :param model: model name
        :param credentials: model credentials
        :return:
        """
        if 'auth_method' not in credentials:
            raise CredentialsValidateFailedError("Authentication method 'auth_method' is missing in credentials.")

        inference_profile_id = credentials.get("inference_profile_id")
        if inference_profile_id:
            validate_inference_profile(inference_profile_id, credentials)
            logger.info(f"Successfully validated inference profile: {inference_profile_id}")

        try:
            if credentials['auth_method'] == 'IAM_Role':
                return
            elif credentials['auth_method'] == 'Access_Secret_Key':
                if credentials['aws_access_key_id'] and credentials['aws_secret_access_key']:
                    return
            elif credentials['auth_method'] == 'API_Key':
                if credentials['bedrock_api_key']:
                    return

            raise CredentialsValidateFailedError(f"Invalid or incomplete credentials for auth_method: {credentials.get('auth_method')}")
        except Exception as ex:
            raise CredentialsValidateFailedError(str(ex))

    def _list_foundation_models(self, credentials: dict) -> list[str]:
        """
        List available foundation models from Amazon Bedrock
        """
        def remove_context_window_suffix(model_ids):
            """
            使用正则表达式移除模型ID中的context window后缀
            """
            cleaned_ids = []
            for model_id in model_ids:
                if model_id.endswith('k'):
                    parts = model_id.split(':')
                    model_id_no_suffix = ':'.join(parts[:-1])
                    cleaned_ids.append(model_id_no_suffix)
                else:
                    cleaned_ids.append(model_id)
            return list(set(cleaned_ids))
        try:
            bedrock_client = get_bedrock_client("bedrock", credentials)
            response = bedrock_client.list_foundation_models()
            models = []
            for model in response.get('modelSummaries', []):
                models.append(model.get('modelId'))
            return remove_context_window_suffix(models)
        except Exception as e:
            logger.info(f"Error listing Bedrock foundation models: {str(e)}")
            # Fall back to config if there's an error
            raise e

    def _convert_one_message_to_text(
        self, message: PromptMessage, model_prefix: str, model_name: Optional[str] = None
    ) -> str:
        """
        Convert a single message to a string.

        :param message: PromptMessage to convert.
        :return: String representation of the message.
        """
        human_prompt_prefix = ""
        human_prompt_postfix = ""
        ai_prompt = ""

        content = message.content

        if isinstance(message, UserPromptMessage):
            body = content
            if isinstance(content, list):
                body = "".join([c.data for c in content if c.type == PromptMessageContentType.TEXT])
            message_text = f"{human_prompt_prefix} {body} {human_prompt_postfix}"
        elif isinstance(message, AssistantPromptMessage):
            message_text = f"{ai_prompt} {content}"
        elif isinstance(message, SystemPromptMessage):
            message_text = content
        elif isinstance(message, ToolPromptMessage):
            message_text = f"{human_prompt_prefix} {message.content}"
        else:
            raise ValueError(f"Got unknown type {message}")

        return message_text

    def _convert_messages_to_prompt(
            self, messages: list[PromptMessage], model_prefix: str, model_name: Optional[str] = None
    ) -> str:
        """
        Format a list of messages into a full prompt for the Anthropic, Amazon and Llama models

        :param messages: List of PromptMessage to combine.
        :param model_name: specific model name.Optional,just to distinguish llama2 and llama3
        :return: Combined string with necessary human_prompt and ai_prompt tags.
        """
        if not messages:
            return ""

        messages = messages.copy()  # don't mutate the original list
        if not isinstance(messages[-1], AssistantPromptMessage):
            messages.append(AssistantPromptMessage(content=""))

        text = "".join(self._convert_one_message_to_text(message, model_prefix, model_name) for message in messages)

        # trim off the trailing ' ' that might come from the "Assistant: "
        return text.rstrip()

    def _create_payload(
        self,
        model: str,
        prompt_messages: list[PromptMessage],
        model_parameters: dict,
        stop: Optional[list[str]] = None,
        stream: bool = True,
    ):
        """
        Create payload for bedrock api call depending on model provider
        """
        payload = {}
        if model.startswith('us.') or model.startswith('eu.') or model.startswith('apac.'):
            model_prefix = model.split(".")[1]
        else:
            model_prefix = model.split(".")[0]

        if model_prefix == "ai21":
            payload["temperature"] = model_parameters.get("temperature")
            payload["topP"] = model_parameters.get("topP")
            payload["maxTokens"] = model_parameters.get("maxTokens")
            payload["prompt"] = self._convert_messages_to_prompt(prompt_messages, model_prefix)

            if model_parameters.get("presencePenalty"):
                payload["presencePenalty"] = {model_parameters.get("presencePenalty")}
            if model_parameters.get("frequencyPenalty"):
                payload["frequencyPenalty"] = {model_parameters.get("frequencyPenalty")}
            if model_parameters.get("countPenalty"):
                payload["countPenalty"] = {model_parameters.get("countPenalty")}

        elif model_prefix == "cohere":
            payload = {**model_parameters}
            payload["prompt"] = prompt_messages[0].content
            payload["stream"] = stream

        else:
            raise ValueError(f"Got unknown model prefix {model_prefix}")

        return payload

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
        bedrock_client = get_bedrock_client("bedrock-runtime", credentials)

        model_prefix = model.split(".")[0]
        payload = self._create_payload(model, prompt_messages, model_parameters, stop, stream)

        # need workaround for ai21 models which doesn't support streaming
        if stream and model_prefix != "ai21":
            invoke = bedrock_client.invoke_model_with_response_stream
        else:
            invoke = bedrock_client.invoke_model

        try:
            body_jsonstr = json.dumps(payload)
            response = invoke(modelId=model, contentType="application/json", accept="*/*", body=body_jsonstr)
        except ClientError as ex:
            error_code = ex.response["Error"]["Code"]
            full_error_msg = f"{error_code}: {ex.response['Error']['Message']}"
            raise self._map_client_to_invoke_error(error_code, full_error_msg)

        except (EndpointConnectionError, NoRegionError, ServiceNotInRegionError) as ex:
            raise InvokeConnectionError(str(ex))

        except UnknownServiceError as ex:
            raise InvokeServerUnavailableError(str(ex))

        # Re-raise any other exception (NameError, TypeError, ValueError, etc.) so
        # real bugs surface instead of being wrapped in a generic InvokeError.
        # The previous bare `except Exception` swallowed an undefined-name
        # bug and re-raised as InvokeError, hiding the root cause from the
        # caller and from any future maintainer reading the call site. See
        # issue #3564.

        if stream:
            return self._handle_generate_stream_response(model, credentials, response, prompt_messages)

        return self._handle_generate_response(model, credentials, response, prompt_messages)

    def _handle_generate_response(
        self, model: str, credentials: dict, response: dict, prompt_messages: list[PromptMessage]
    ) -> LLMResult:
        """
        Handle llm response

        :param model: model name
        :param credentials: credentials
        :param response: response
        :param prompt_messages: prompt messages
        :return: llm response
        """
        response_body = json.loads(response.get("body").read().decode("utf-8"))

        finish_reason = response_body.get("error")

        if finish_reason is not None:
            raise InvokeError(finish_reason)

        # get output text and calculate num tokens based on model / provider
        model_prefix = model.split(".")[0]

        if model_prefix == "ai21":
            output = response_body.get("completions")[0].get("data").get("text")
            prompt_tokens = len(response_body.get("prompt").get("tokens"))
            completion_tokens = len(response_body.get("completions")[0].get("data").get("tokens"))

        elif model_prefix == "cohere":
            output = response_body.get("generations")[0].get("text")
            prompt_tokens = self.get_num_tokens(model, credentials, prompt_messages)
            completion_tokens = self.get_num_tokens(model, credentials, output or "")

        else:
            raise ValueError(f"Got unknown model prefix {model_prefix} when handling block response")

        # construct assistant message from output
        assistant_prompt_message = AssistantPromptMessage(content=output)

        # calculate usage
        usage = self._calc_response_usage(model, credentials, prompt_tokens, completion_tokens)

        # construct response
        result = LLMResult(
            model=model,
            prompt_messages=prompt_messages,
            message=assistant_prompt_message,
            usage=usage,
        )

        return result

    def _handle_generate_stream_response(
        self, model: str, credentials: dict, response: dict, prompt_messages: list[PromptMessage]
    ) -> Generator:
        """
        Handle llm stream response

        :param model: model name
        :param credentials: credentials
        :param response: response
        :param prompt_messages: prompt messages
        :return: llm response chunk generator result
        """
        model_prefix = model.split(".")[0]
        if model_prefix == "ai21":
            response_body = json.loads(response.get("body").read().decode("utf-8"))

            content = response_body.get("completions")[0].get("data").get("text")
            finish_reason = response_body.get("completions")[0].get("finish_reason")

            prompt_tokens = len(response_body.get("prompt").get("tokens"))
            completion_tokens = len(response_body.get("completions")[0].get("data").get("tokens"))
            usage = self._calc_response_usage(model, credentials, prompt_tokens, completion_tokens)
            yield LLMResultChunk(
                model=model,
                prompt_messages=prompt_messages,
                delta=LLMResultChunkDelta(
                    index=0, message=AssistantPromptMessage(content=content), finish_reason=finish_reason, usage=usage
                ),
            )
            return

        stream = response.get("body")
        if not stream:
            raise InvokeError("No response body")

        index = -1
        for event in stream:
            chunk = event.get("chunk")

            if not chunk:
                exception_name = next(iter(event))
                full_ex_msg = f"{exception_name}: {event[exception_name]['message']}"
                raise self._map_client_to_invoke_error(exception_name, full_ex_msg)

            payload = json.loads(chunk.get("bytes").decode())

            model_prefix = model.split(".")[0]
            if model_prefix == "cohere":
                content_delta = payload.get("text")
                finish_reason = payload.get("finish_reason")

            else:
                raise ValueError(f"Got unknown model prefix {model_prefix} when handling stream response")

            # transform assistant message to prompt message
            assistant_prompt_message = AssistantPromptMessage(
                content=content_delta or "",
            )
            index += 1

            if not finish_reason:
                yield LLMResultChunk(
                    model=model,
                    prompt_messages=prompt_messages,
                    delta=LLMResultChunkDelta(index=index, message=assistant_prompt_message),
                )

            else:
                # get num tokens from metrics in last chunk
                prompt_tokens = payload["amazon-bedrock-invocationMetrics"]["inputTokenCount"]
                completion_tokens = payload["amazon-bedrock-invocationMetrics"]["outputTokenCount"]

                # transform usage
                usage = self._calc_response_usage(model, credentials, prompt_tokens, completion_tokens)

                yield LLMResultChunk(
                    model=model,
                    prompt_messages=prompt_messages,
                    delta=LLMResultChunkDelta(
                        index=index, message=assistant_prompt_message, finish_reason=finish_reason, usage=usage
                    ),
                )

    @property
    def _invoke_error_mapping(self) -> dict[type[InvokeError], list[type[Exception]]]:
        """
        Map model invoke error to unified error
        The key is the ermd = genai.GenerativeModel(model) error type thrown to the caller
        The value is the md = genai.GenerativeModel(model) error type thrown by the model,
        which needs to be converted into a unified error type for the caller.

        :return: Invoke emd = genai.GenerativeModel(model) error mapping
        """
        return {
            InvokeConnectionError: [],
            InvokeServerUnavailableError: [],
            InvokeRateLimitError: [],
            InvokeAuthorizationError: [],
            InvokeBadRequestError: [],
        }

    def _map_client_to_invoke_error(self, error_code: str, error_msg: str) -> type[InvokeError]:
        """
        Map client error to invoke error

        :param error_code: error code
        :param error_msg: error message
        :return: invoke error
        """

        if error_code == "AccessDeniedException":
            return InvokeAuthorizationError(error_msg)
        elif error_code in {"ResourceNotFoundException", "ValidationException"}:
            return InvokeBadRequestError(error_msg)
        elif error_code in {"ThrottlingException", "ServiceQuotaExceededException"}:
            return InvokeRateLimitError(error_msg)
        elif error_code in {
            "ModelTimeoutException",
            "ModelErrorException",
            "InternalServerException",
            "ModelNotReadyException",
        }:
            return InvokeServerUnavailableError(error_msg)
        elif error_code == "ModelStreamErrorException":
            return InvokeConnectionError(error_msg)

        return InvokeError(error_msg)

    def _get_inference_profile_parameter_rules(self, model_schema, underlying_model_id: str = None) -> list:
        """
        Extract allowed parameter rules from model schema for inference profiles

        :param model_schema: The predefined model schema
        :param underlying_model_id: The underlying model ID (for model-specific filtering)
        :return: List of parameter rules suitable for inference profiles
        """
        if not model_schema.parameter_rules:
            return []

        # Always exclude model_name since it's determined by inference profile
        excluded_params = ['model_name']
        if underlying_model_id and model_ids.strip_profile_prefix(underlying_model_id) == "anthropic.claude-haiku-5-5":
            excluded_params.extend(["temperature", "top_p", "top_k", "reasoning_type", "reasoning_budget"])

        # Apply model-specific filtering if underlying_model_id is available
        allowed_parameter_rules = []
        for rule in model_schema.parameter_rules:
            if rule.name in excluded_params:
                continue

            # For Anthropic models, include response_format only if it's an Anthropic model
            if rule.name == 'response_format':
                if underlying_model_id and "anthropic.claude" not in underlying_model_id:
                    continue  # Skip response_format for non-Anthropic models
                elif not underlying_model_id:
                    # Fallback case: only include if this is an Anthropic schema
                    if not (hasattr(model_schema, 'model') and model_schema.model == "anthropic claude"):
                        continue

            allowed_parameter_rules.append(rule)

        return allowed_parameter_rules

    def _model_id_matches_schema(self, model_id: str, model_schema) -> bool:
        """
        Check if a model ID matches a predefined model schema

        :param model_id: The model ID from inference profile (e.g., anthropic.claude-3-5-sonnet-20241022-v2:0)
        :param model_schema: The predefined model schema
        :return: True if the model ID matches the schema
        """
        # Extract the model family from the model ID and check individual models first
        if "anthropic.claude" in model_id:
            # Claude 5 generation models have a distinct parameter surface
            if model_ids.is_claude5_profile_id(model_id):
                return (model_schema.model == "anthropic claude 5" or
                       model_schema.model.startswith("claude-5-"))
            return (model_schema.model == "anthropic claude" or
                   model_schema.model.startswith("claude-"))
        elif "amazon.nova" in model_id:
            return (model_schema.model == "amazon nova" or
                   model_schema.model.startswith("nova-"))
        elif "cohere.command" in model_id:
            return (model_schema.model == "cohere" or
                   model_schema.model.startswith("cohere-"))
        elif "ai21" in model_id:
            return model_schema.model == "ai21"
        elif "meta.llama" in model_id:
            return model_schema.model == "meta"
        elif "mistral" in model_id:
            return model_schema.model == "mistral"
        elif "deepseek" in model_id:
            return model_schema.model == "deepseek"

        return False

    def _map_model_id_to_name(self, model_id: str) -> Optional[str]:
        """
        Map a Bedrock model ID to a model name for pricing lookup.

        :param model_id: The Bedrock model ID (e.g., 'anthropic.claude-3-5-sonnet-20241022-v2:0')
        :return: The model name or None
        """
        # Reverse lookup from model_ids
        from . import model_ids

        # Remove version suffix if present
        base_model_id = model_id.split(':')[0] if ':' in model_id else model_id

        # Search through all model families
        for family, models in model_ids.BEDROCK_MODEL_IDS.items():
            for name, id_value in models.items():
                # Compare base IDs without version
                base_id_value = id_value.split(':')[0] if ':' in id_value else id_value
                if base_id_value == base_model_id or id_value == model_id:
                    return name

        return None

    def _get_model_specific_pricing(self, model: str, model_name: str, model_schemas: list):
        """
        Get model-specific pricing based on model name.
        First tries to find exact model match from model_configurations directory, then falls back to family pricing.

        :param model: The model family (e.g., 'anthropic-claude')
        :param model_name: The specific model name (e.g., 'Claude 3.5 Sonnet')
        :param model_schemas: List of predefined model schemas
        :return: Pricing configuration or None
        """
        # Create model name mapping for individual model files
        model_name_mapping = {
            # OpenAI GPT-6.1 / GPT-5.x models (Responses API)
            'GPT-6.1 Sol': 'gpt-6-1-sol',
            'GPT-5.6 Sol': 'gpt-5-6-sol',
            'GPT-5.6 Terra': 'gpt-5-6-terra',
            'GPT-5.6 Luna': 'gpt-5-6-luna',
            'GPT-5.5': 'gpt-5-5',
            'GPT-5.4': 'gpt-5-4',
            # Claude models
            # Claude 5 generation models
            'Opus 5.5': 'claude-5-5-opus',
            'Sonnet 5.5': 'claude-5-5-sonnet',
            'Haiku 5.5': 'claude-5-5-haiku',
            'Fable 5.1': 'claude-5-1-fable',
            'Opus 5': 'claude-5-opus',
            'Sonnet 5': 'claude-5-sonnet',
            'Fable 5': 'claude-5-fable',
            'Claude 4.8 Opus': 'claude-4-8-opus',
            'Claude 4.7 Opus': 'claude-4-7-opus',
            'Claude 4.0 Sonnet': 'claude-4-sonnet',
            'Claude 4.0 Opus': 'claude-4-opus',
            'Claude 3.7 Sonnet': 'claude-3-7-sonnet',
            'Claude 3.5 Haiku': 'claude-3-5-haiku',
            'Claude 3.5 Sonnet': 'claude-3-5-sonnet',
            'Claude 3.5 Sonnet V2': 'claude-3-5-sonnet',
            'Claude 3 Haiku': 'claude-3-haiku',
            'Claude 3 Sonnet': 'claude-3-sonnet',
            'Claude 3 Opus': 'claude-3-opus',
            # Nova models
            'Nova Micro': 'nova-micro',
            'Nova Lite': 'nova-lite',
            'Nova Pro': 'nova-pro',
            # Cohere models
            'Command': 'cohere-command',
            'Command Light': 'cohere-command-light',
            'Command R': 'cohere-command-r',
            'Command R+': 'cohere-command-rplus'
        }

        # First, try to load individual model pricing from model_configurations subdirectory
        individual_model_name = model_name_mapping.get(model_name)
        if individual_model_name:
            try:
                import os
                import yaml
                # Get the directory of this file
                current_dir = os.path.dirname(os.path.abspath(__file__))
                individual_model_path = os.path.join(current_dir, 'model_configurations', f'{individual_model_name}.yaml')

                if os.path.exists(individual_model_path):
                    with open(individual_model_path, 'r', encoding='utf-8') as f:
                        model_config = yaml.safe_load(f)
                        if 'pricing' in model_config:
                            return model_config['pricing']
            except Exception as e:
                # If individual model file loading fails, continue to fallback
                pass

        # Fallback: try to find individual model in existing schemas (for backward compatibility)
        if individual_model_name:
            for schema in model_schemas:
                if schema.model == individual_model_name:
                    return schema.pricing

        # If no model family provided, skip family pricing lookup
        if not model:
            return None

        # If no individual model found, try family pricing
        # Look for exact model match first
        for schema in model_schemas:
            if schema.model == model:
                return schema.pricing

        # If exact match not found, try with different formats
        # Sometimes model might be passed as 'anthropic claude' vs 'anthropic-claude'
        model_variants = [
            model.replace('-', ' '),  # 'anthropic-claude' -> 'anthropic claude'
            model.replace(' ', '-'),  # 'anthropic claude' -> 'anthropic-claude'
            model.lower(),
            model.lower().replace('-', ' '),
            model.lower().replace(' ', '-')
        ]

        for schema in model_schemas:
            for variant in model_variants:
                if schema.model == variant:
                    return schema.pricing

        return None

    def _calc_response_usage(self, model: str, credentials: dict, prompt_tokens: int, completion_tokens: int):
        """
        Calculate response usage with per-model pricing support.

        :param model: model name
        :param credentials: model credentials
        :param prompt_tokens: number of prompt tokens
        :param completion_tokens: number of completion tokens
        :return: LLMUsage
        """
        # Get model-specific pricing if available
        model_parameters = credentials.get('model_parameters', {})
        model_name = model_parameters.get('model_name')

        if model_name:
            # Try to get model-specific pricing
            model_schemas = self.predefined_models()
            model_pricing = self._get_model_specific_pricing(model, model_name, model_schemas)

            if model_pricing:
                # Use model-specific pricing
                from dify_plugin.entities.model.llm import LLMUsage

                # Handle both dict and object pricing formats
                if isinstance(model_pricing, dict):
                    input_price = float(model_pricing['input'])
                    output_price = float(model_pricing['output'])
                    unit_price = float(model_pricing['unit'])
                    currency = model_pricing.get('currency', 'USD')
                else:
                    # Object with attributes
                    input_price = float(model_pricing.input)
                    output_price = float(model_pricing.output)
                    unit_price = float(model_pricing.unit)
                    currency = model_pricing.currency

                # Calculate costs correctly: (tokens × price) ÷ unit_tokens
                input_cost = (prompt_tokens * input_price) / (1.0 / unit_price)
                output_cost = (completion_tokens * output_price) / (1.0 / unit_price)

                # Round to avoid floating point precision issues
                input_cost = round(input_cost, 8)
                output_cost = round(output_cost, 8)
                total_cost = round(input_cost + output_cost, 8)

                # Get latency from parent class by calling it first
                parent_usage = super()._calc_response_usage(model, credentials, prompt_tokens, completion_tokens)

                return LLMUsage(
                    prompt_tokens=prompt_tokens,
                    prompt_unit_price=input_price,
                    prompt_price_unit=unit_price,
                    prompt_price=input_cost,
                    completion_tokens=completion_tokens,
                    completion_unit_price=output_price,
                    completion_price_unit=unit_price,
                    completion_price=output_cost,
                    total_tokens=prompt_tokens + completion_tokens,
                    total_price=total_cost,
                    currency=currency,
                    latency=parent_usage.latency,  # Use parent's latency calculation
                )

        # Fallback to parent class implementation
        return super()._calc_response_usage(model, credentials, prompt_tokens, completion_tokens)

    # -------------------------------------------------------------------------
    # bedrock-mantle / OpenAI Responses API path (GPT-5.5, GPT-5.4)
    # https://docs.aws.amazon.com/bedrock/latest/userguide/model-card-openai-gpt-55.html
    # -------------------------------------------------------------------------

    @staticmethod
    def _map_openai_exception(ex: Exception) -> None:
        """Map openai SDK exceptions to the corresponding Dify invoke error types."""
        try:
            import openai
            if isinstance(ex, openai.APIConnectionError):
                raise InvokeConnectionError(str(ex))
            elif isinstance(ex, openai.AuthenticationError):
                raise InvokeAuthorizationError(str(ex))
            elif isinstance(ex, openai.RateLimitError):
                raise InvokeRateLimitError(str(ex))
            elif isinstance(ex, openai.BadRequestError):
                raise InvokeBadRequestError(str(ex))
            elif isinstance(ex, openai.InternalServerError):
                raise InvokeServerUnavailableError(str(ex))
        except ImportError:
            pass
        raise InvokeError(str(ex))

    def _get_mantle_auth_token(self, credentials: dict) -> str:
        """
        Return a Bearer token for the bedrock-mantle endpoint.

        - API_Key auth: use the long-term Bedrock API key directly.
        - Access_Secret_Key / IAM_Role: generate a short-lived token via
          aws-bedrock-token-generator (official AWS library).
        """
        # Match get_bedrock_client(): omit auth_method → Access_Secret_Key, so
        # configured access/secret keys are used on mantle the same way as Converse.
        auth_method = credentials.get("auth_method", "Access_Secret_Key")
        region = credentials.get("aws_region", "us-east-2")

        if auth_method == "API_Key":
            api_key = credentials.get("bedrock_api_key")
            if not api_key:
                raise InvokeBadRequestError("bedrock_api_key is required for API_Key auth")
            return api_key

        # IAM_Role or Access_Secret_Key: generate a short-lived bearer token.
        try:
            from aws_bedrock_token_generator import provide_token
        except ImportError:
            raise InvokeBadRequestError(
                "aws-bedrock-token-generator is required for IAM-based authentication "
                "with GPT-5.5/5.4. Install it with: pip install aws-bedrock-token-generator"
            )

        aws_access_key_id = credentials.get("aws_access_key_id")
        aws_secret_access_key = credentials.get("aws_secret_access_key")

        if auth_method == "Access_Secret_Key" and aws_access_key_id and aws_secret_access_key:
            provider = _StaticCredentialsProvider(
                access_key=aws_access_key_id,
                secret_key=aws_secret_access_key,
                token=credentials.get("aws_session_token"),
            )
            return provide_token(region=region, aws_credentials_provider=provider)

        # IAM_Role: rely on the environment (instance profile, env vars, etc.)
        return provide_token(region=region)

    def _build_responses_api_input(self, prompt_messages: list[PromptMessage]) -> list[dict]:
        """Convert Dify prompt messages to OpenAI Responses API input format.

        Text-only user messages keep a plain-string ``content``. Multimodal
        user messages are converted to a Responses API content-item list so
        images (vision) are forwarded to the model instead of being silently
        dropped. GPT-5.6/5.5/5.4 on the bedrock-mantle endpoint expose the
        OpenAI Responses API, so image parts use the ``input_image`` content
        type — mirrors the reference implementation in models/openai
        (responses.py).
        """
        result = []
        for message in prompt_messages:
            if isinstance(message, SystemPromptMessage):
                result.append({"role": "system", "content": message.content or ""})
            elif isinstance(message, UserPromptMessage):
                if isinstance(message.content, str):
                    content = message.content
                else:
                    content = self._convert_responses_api_user_content(message.content)
                result.append({"role": "user", "content": content})
            elif isinstance(message, AssistantPromptMessage):
                if message.content or not message.tool_calls:
                    result.append({"role": "assistant", "content": message.content or ""})
                result.extend(
                    {
                        "type": "function_call",
                        "call_id": call.id,
                        "name": call.function.name,
                        "arguments": call.function.arguments,
                    }
                    for call in message.tool_calls
                )
            elif isinstance(message, ToolPromptMessage):
                result.append({
                    "type": "function_call_output",
                    "call_id": message.tool_call_id,
                    "output": message.content or "",
                })
        return result

    @staticmethod
    def _convert_responses_api_user_content(contents: list) -> list[dict]:
        """Convert a multimodal user-message content list into OpenAI Responses
        API input content items.

        Text -> ``{"type": "input_text", "text": ...}``
        Image -> ``{"type": "input_image", "image_url": <data uri or url>, "detail": ...}``

        ``ImagePromptMessageContent.data`` returns the source URL when present,
        otherwise a ``data:<mime>;base64,<data>`` URI — both are accepted by the
        Responses API ``image_url`` field.

        :raises InvokeBadRequestError: for an image part with neither a url nor
            base64 data, or for a content type the mantle GPT-5.x models cannot
            accept (audio/video/document).
        """
        items: list[dict] = []
        for content in contents:
            if content.type == PromptMessageContentType.TEXT:
                content = cast(TextPromptMessageContent, content)
                items.append({"type": "input_text", "text": content.data})
            elif content.type == PromptMessageContentType.IMAGE:
                content = cast(ImagePromptMessageContent, content)
                if not content.url and not content.base64_data:
                    raise InvokeBadRequestError("Image input must include a url or base64 data")
                items.append({
                    "type": "input_image",
                    "image_url": content.data,
                    "detail": content.detail.value,
                })
            else:
                raise InvokeBadRequestError(
                    f"Unsupported content type '{content.type}' for GPT-5.x on the "
                    "bedrock-mantle endpoint; only text and image inputs are supported."
                )
        return items

    def _generate_with_responses_api(
        self,
        model_id: str,
        credentials: dict,
        prompt_messages: list[PromptMessage],
        model_parameters: dict,
        stop: Optional[list[str]] = None,
        stream: bool = True,
        user: Optional[str] = None,
        tools: Optional[list[PromptMessageTool]] = None,
    ) -> Union[LLMResult, Generator]:
        """
        Invoke GPT-5.5 / GPT-5.4 via bedrock-mantle endpoint using the OpenAI Responses API.
        Authentication supports API Key, Access/Secret Key, and IAM Role.
        """
        try:
            from openai import OpenAI
        except ImportError:
            raise InvokeBadRequestError(
                "openai package is required for GPT-5.5/5.4. "
                "Install it with: pip install openai"
            )

        region = credentials.get("aws_region", "us-east-2")
        token = self._get_mantle_auth_token(credentials)
        base_url = f"https://bedrock-mantle.{region}.api.aws/openai/v1"
        if model_id in model_ids.GPT6_MODEL_IDS:
            # bedrock-mantle serves GPT-6 in few regions (see
            # model_ids.GPT6_MODEL_IDS); bedrock-runtime's OpenAI-compatible
            # endpoint takes their us./global. inference profiles instead.
            try:
                model_id = model_ids.resolve_gpt6_profile_id(
                    model_id, model_parameters.get("cross-region", "disabled"), region
                )
            except ValueError as e:
                raise InvokeBadRequestError(str(e))
            base_url = f"https://bedrock-runtime.{region}.amazonaws.com/openai/v1"

        client = OpenAI(api_key=token, base_url=base_url)
        input_messages = self._build_responses_api_input(prompt_messages)

        params: dict = {
            "model": model_id,
            "input": input_messages,
            "stream": stream,
        }

        # Copy to avoid mutating the caller's dict (retry mechanisms may reuse it).
        model_parameters = model_parameters.copy()
        model_name = model_parameters.pop("model_name", None)
        model_parameters.pop("cross-region", None)
        model_parameters.pop("system_cache_checkpoint", None)
        model_parameters.pop("latest_two_messages_cache_checkpoint", None)
        model_parameters.pop("response_format", None)

        if "max_tokens" in model_parameters:
            params["max_output_tokens"] = model_parameters["max_tokens"]
        if "temperature" in model_parameters:
            params["temperature"] = model_parameters["temperature"]
        # NOTE: top_p is intentionally NOT forwarded on the bedrock-mantle path.
        # GPT-5.5 / GPT-5.6 reject top_p outright (400 unsupported_parameter), and
        # even GPT-5.4 rejects it once reasoning is active (which it is by default
        # here). These are reasoning models driven by reasoning_effort, so top_p
        # does not apply. It remains in openai.yaml only for the GPT OSS Converse
        # models, which are handled on a separate code path.
        # GPT-5.6/5.5/5.4 reasoning models: pass reasoning effort through the
        # Responses API. Effort values: none, low, medium, high, xhigh, max.
        reasoning_effort = model_parameters.get("reasoning_effort")
        if reasoning_effort:
            params["reasoning"] = {"effort": reasoning_effort}
        if tools:
            # Same function-tool shape as models/openai (responses.py).
            params["tools"] = [
                {
                    "type": "function",
                    "name": tool.name,
                    "description": tool.description,
                    "parameters": tool.parameters,
                    "strict": False,
                }
                for tool in tools
            ]

        # Store model_name for pricing calculation, deriving it from model_id if not set.
        credentials_for_pricing = credentials.copy()
        if model_name:
            resolved_model_name = model_name
        elif "gpt-6.1-sol" in model_id:
            resolved_model_name = "GPT-6.1 Sol"
        elif "gpt-6-sol" in model_id:
            resolved_model_name = "GPT-6 Sol"
        elif "gpt-6-luna" in model_id:
            resolved_model_name = "GPT-6 Luna"
        elif "gpt-6-astra" in model_id:
            resolved_model_name = "GPT-6 Astra"
        elif "gpt-5.6-sol" in model_id:
            resolved_model_name = "GPT-5.6 Sol"
        elif "gpt-5.6-terra" in model_id:
            resolved_model_name = "GPT-5.6 Terra"
        elif "gpt-5.6-luna" in model_id:
            resolved_model_name = "GPT-5.6 Luna"
        elif "gpt-5.5" in model_id:
            resolved_model_name = "GPT-5.5"
        else:
            resolved_model_name = "GPT-5.4"
        credentials_for_pricing["model_parameters"] = {
            **credentials_for_pricing.get("model_parameters", {}),
            "model_name": resolved_model_name,
        }

        try:
            response = client.responses.create(**params)
            if stream:
                return self._handle_responses_api_stream(
                    model_id, credentials_for_pricing, response, prompt_messages
                )
            else:
                return self._handle_responses_api_response(
                    model_id, credentials_for_pricing, response, prompt_messages
                )
        except Exception as ex:
            self._map_openai_exception(ex)

    def _handle_responses_api_response(
        self,
        model: str,
        credentials: dict,
        response,
        prompt_messages: list[PromptMessage],
    ) -> LLMResult:
        """Convert a non-streaming OpenAI Responses API response to LLMResult."""
        text = response.output_text or ""
        usage = getattr(response, "usage", None)
        prompt_tokens = getattr(usage, "input_tokens", 0) if usage else 0
        completion_tokens = getattr(usage, "output_tokens", 0) if usage else 0
        dify_usage = self._calc_response_usage(model, credentials, prompt_tokens, completion_tokens)
        tool_calls = [
            self._responses_api_tool_call(item)
            for item in (getattr(response, "output", None) or [])
            if getattr(item, "type", None) == "function_call"
        ]

        return LLMResult(
            model=model,
            prompt_messages=prompt_messages,
            message=AssistantPromptMessage(content=text, tool_calls=tool_calls),
            usage=dify_usage,
        )

    @staticmethod
    def _responses_api_tool_call(item) -> AssistantPromptMessage.ToolCall:
        """Convert a Responses API ``function_call`` output item to a Dify tool call."""
        return AssistantPromptMessage.ToolCall(
            id=item.call_id,
            type="function",
            function=AssistantPromptMessage.ToolCall.ToolCallFunction(
                name=item.name, arguments=item.arguments
            ),
        )

    def _handle_responses_api_stream(
        self,
        model: str,
        credentials: dict,
        stream_response,
        prompt_messages: list[PromptMessage],
    ) -> Generator:
        """Convert a streaming OpenAI Responses API response to LLMResultChunk generator."""
        index = 0
        input_tokens = 0
        output_tokens = 0

        try:
            for event in stream_response:
                event_type = type(event).__name__

                if event_type == "ResponseTextDeltaEvent":
                    delta_text = getattr(event, "delta", "")
                    if delta_text:
                        yield LLMResultChunk(
                            model=model,
                            prompt_messages=prompt_messages,
                            delta=LLMResultChunkDelta(
                                index=index,
                                message=AssistantPromptMessage(content=delta_text),
                            ),
                        )
                        index += 1

                elif event_type in ("ResponseCompletedEvent", "ResponseIncompleteEvent"):
                    # A stream cut off by max_output_tokens ends with
                    # response.incomplete instead of response.completed; it
                    # still carries usage, so close the stream the same way.
                    resp = getattr(event, "response", None)
                    usage = getattr(resp, "usage", None) if resp else None
                    if usage:
                        input_tokens = getattr(usage, "input_tokens", 0)
                        output_tokens = getattr(usage, "output_tokens", 0)
                    dify_usage = self._calc_response_usage(
                        model, credentials, input_tokens, output_tokens
                    )
                    finish_reason = "stop"
                    if event_type == "ResponseIncompleteEvent":
                        # Same mapping as models/openai (stream.py).
                        reason = getattr(getattr(resp, "incomplete_details", None), "reason", None)
                        finish_reason = {
                            "max_output_tokens": "length",
                            "content_filter": "content_filter",
                        }.get(reason, "incomplete")
                    yield LLMResultChunk(
                        model=model,
                        prompt_messages=prompt_messages,
                        delta=LLMResultChunkDelta(
                            index=index,
                            message=AssistantPromptMessage(content=""),
                            finish_reason=finish_reason,
                            usage=dify_usage,
                        ),
                    )

                elif event_type == "ResponseOutputItemDoneEvent":
                    item = getattr(event, "item", None)
                    if getattr(item, "type", None) == "function_call":
                        yield LLMResultChunk(
                            model=model,
                            prompt_messages=prompt_messages,
                            delta=LLMResultChunkDelta(
                                index=index,
                                message=AssistantPromptMessage(
                                    content="", tool_calls=[self._responses_api_tool_call(item)]
                                ),
                            ),
                        )
                        index += 1
        except Exception as ex:
            self._map_openai_exception(ex)
