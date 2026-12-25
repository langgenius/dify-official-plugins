import base64
import io
import json
import re
import copy
from collections.abc import Generator, Iterable, Sequence
from decimal import Decimal
from typing import Any, Mapping, Optional, Union, cast
import logging

import anthropic
import requests
from anthropic import Anthropic, Stream, Timeout
from anthropic.types import (
    ContentBlockDeltaEvent,
    Message,
    MessageDeltaEvent,
    MessageStartEvent,
    MessageStopEvent,
    MessageStreamEvent,
    MetadataParam,
    RefusalStopDetails,
    Usage,
)

from ._metadata import apply_dify_metadata_if_enabled
from . import _strict_usage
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
    LLMUsage,
)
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
from PIL import Image

THINK_START = "<think>\n"
THINK_END = "\n</think>\n\n"

ANTHROPIC_BLOCK_MODE_PROMPT = 'You should always follow the instructions and output a valid {{block}} object.\nThe structure of the {{block}} object you can found in the instructions, use {"answer": "$your_answer"} as the default structure\nif you are not sure about the structure.\n\n<instructions>\n{{instructions}}\n</instructions>\n'


def _debug_logging_enabled() -> bool:
    """Whether DEBUG-level logging is active, guarding expensive payload
    serialization (request/response/tool payloads are large and contain user
    content that should not be serialized at INFO)."""
    return logging.getLogger().isEnabledFor(logging.DEBUG)


class PromptCachingHandler:
    CACHE_CONTROL_TYPE = "ephemeral"

    def __init__(
        self,
        prompt_messages: Sequence[PromptMessage],
        enable_system_cache: bool = False,
        cache_control: Optional[dict[str, str]] = None,
    ):
        self.prompt_messages = prompt_messages
        self.enable_system_cache = enable_system_cache
        self.cache_control = cache_control or {"type": self.CACHE_CONTROL_TYPE}

    def get_cache_control(self) -> dict[str, str]:
        return dict(self.cache_control)

    def get_system_prompt(self) -> Union[str, list[dict]]:
        system_components = []
        raw_system_content_parts = []
        for message in self.prompt_messages:
            if isinstance(message, SystemPromptMessage):
                if isinstance(message.content, str):
                    raw_system_content_parts.append(message.content.strip())
                elif isinstance(message.content, list):
                    for c in message.content:
                        if isinstance(c, TextPromptMessageContent):
                            raw_system_content_parts.append(c.data.strip())
                else:
                    raise ValueError(
                        f"Unknown system prompt message content type {type(message.content)}"
                    )

        system_content_str = "\n".join(raw_system_content_parts)

        if self.enable_system_cache and "<cache>" in system_content_str:
            parts = re.split(
                r"(<cache>.*?</cache>)", system_content_str, flags=re.DOTALL
            )
            for part in parts:
                if not part:
                    continue
                if part.startswith("<cache>") and part.endswith("</cache>"):
                    cached_content = part[len("<cache>") : -len("</cache>")]
                    if cached_content:
                        system_components.append(
                            {
                                "type": "text",
                                "text": cached_content,
                                "cache_control": self.get_cache_control(),
                            }
                        )
                elif part:
                    system_components.append({"type": "text", "text": part})
        elif system_content_str:
            system_components.append({"type": "text", "text": system_content_str})

        system: Union[str, list[dict]] = ""
        if system_components:
            if any("cache_control" in comp for comp in system_components):
                system = system_components
            else:
                system = "\n".join(
                    comp["text"] for comp in system_components if comp.get("text")
                )

        return system

    # --- Pricing Helpers -------------------------------------------------
    # 5m cache write incurs a 25% premium (1.25×) on the written tokens
    # 1h cache write incurs a 100% premium (2×) on the written tokens
    # Cache read receives a 90% discount (0.1×) on the read tokens

    CACHE_WRITE_5M_MULTIPLIER: float = 1.25
    CACHE_WRITE_1H_MULTIPLIER: float = 2.0
    CACHE_READ_MULTIPLIER: float = 0.1

    @classmethod
    def calc_adjusted_prompt_tokens(
        cls,
        base_prompt_tokens: int,
        cache_creation_input_tokens: int = 0,
        cache_read_input_tokens: int = 0,
        cache_creation_5m_input_tokens: int = 0,
        cache_creation_1h_input_tokens: int = 0,
        cache_creation_fallback_multiplier: float = CACHE_WRITE_5M_MULTIPLIER,
        cache_read_multiplier: float = CACHE_READ_MULTIPLIER,
    ) -> int:
        """Return billing-adjusted prompt tokens.

        Args:
            base_prompt_tokens: The raw prompt tokens counted by the API.
            cache_creation_input_tokens: Tokens written to cache in this request.
            cache_read_input_tokens: Tokens read from cache in this request.
        Returns:
            int: Adjusted prompt tokens to be billed.
        """
        adjusted = base_prompt_tokens

        if cache_creation_5m_input_tokens > 0 or cache_creation_1h_input_tokens > 0:
            adjusted += int(
                cache_creation_5m_input_tokens * cls.CACHE_WRITE_5M_MULTIPLIER
            )
            adjusted += int(
                cache_creation_1h_input_tokens * cls.CACHE_WRITE_1H_MULTIPLIER
            )
        elif cache_creation_input_tokens > 0:
            adjusted += int(
                cache_creation_input_tokens * cache_creation_fallback_multiplier
            )

        if cache_read_input_tokens > 0:
            adjusted += int(cache_read_input_tokens * cache_read_multiplier)

        return adjusted


def _signed_content(message: Message | None) -> dict | None:
    if message and any(
        block.type in {"thinking", "redacted_thinking"} for block in message.content
    ):
        return {
            "anthropic_content": [
                block.model_dump(mode="json", exclude_none=True)
                for block in message.content
            ]
        }
    return None


def _message_events(response: Stream) -> Generator:
    # The SDK also emits a second event with the complete text so far for every delta.
    with anthropic.MessageStream(response, anthropic.NOT_GIVEN) as events:
        for event in events:
            if event.type.startswith(("message_", "content_block_")):
                yield event


class AnthropicLargeLanguageModel(LargeLanguageModel):
    PROMPT_CACHING_TTL_PARAMETER = "prompt_caching_ttl"
    VALID_PROMPT_CACHING_TTLS = {"5m", "1h"}
    # Models that enforce the Opus 4.7+ Messages API shape:
    #   - sampling params (temperature/top_p/top_k) rejected with 400
    #   - extended thinking (thinking.budget_tokens) rejected with 400 — adaptive only
    #   - assistant prefill rejected with 400
    #   - thinking content omitted by default — opt in via thinking.display=summarized
    #   - effort / task_budget delivered via output_config
    ADAPTIVE_THINKING_MODELS: tuple[str, ...] = (
        "claude-opus-4-7",
        "claude-opus-4-8",
        "claude-opus-5",
        "claude-sonnet-5",
        "claude-haiku-5",
        "claude-fable-5",
        "claude-mythos-5",
    )
    ALWAYS_ON_ADAPTIVE_THINKING_MODELS: tuple[str, ...] = (
        "claude-opus-5-5",
        "claude-fable-5",
        "claude-mythos-5",
    )
    TASK_BUDGET_SUPPORTED_MODELS: tuple[str, ...] = (
        "claude-opus-4-7",
        "claude-opus-4-8",
        "claude-opus-5",
        "claude-haiku-5",
        "claude-fable-5",
        "claude-mythos-5",
    )
    # Models whose API default is adaptive-on and where thinking can be turned off
    # with thinking: {type: "disabled"}. The thinking toggle is required on these,
    # so false is translated to an explicit disabled (rather than omitting the field,
    # which the API would interpret as its adaptive-on default).
    ADAPTIVE_THINKING_DEFAULT_ON_MODELS: tuple[str, ...] = (
        "claude-sonnet-5",
        "claude-opus-5",
        "claude-haiku-5",
    )
    # Models where thinking can be disabled only at effort `high` or below
    # (thinking.type=disabled combined with effort xhigh/max returns a 400). GA on
    # Claude Opus 5 onward. The plugin clamps effort to high when disabling thinking
    # on these models so the request still succeeds.
    DISABLED_THINKING_EFFORT_CAP_MODELS: tuple[str, ...] = (
        "claude-opus-5",
        "claude-haiku-5",
        "claude-sonnet-5-5",
    )
    # Models where up-front thinking is turned off with thinking.type=between_tools
    # instead of "disabled" (which returns a 400 naming between_tools). between_tools
    # takes no other field and is accepted only at effort low/medium/high, so these
    # models also sit in DISABLED_THINKING_EFFORT_CAP_MODELS for the clamp.
    BETWEEN_TOOLS_THINKING_OFF_MODELS: tuple[str, ...] = ("claude-sonnet-5-5",)

    def __init__(self, model_schemas=None):
        super().__init__(model_schemas or [])
        # Flag to indicate whether tool definitions should include cache_control
        self._tool_cache_enabled = False
        self._system_cache_enabled = False
        self._image_cache_enabled = False
        self._document_cache_enabled = False
        self._tool_results_cache_enabled = False
        self._message_flow_cache_threshold: int = 0
        self._prompt_cache_ttl: Optional[str] = None

    def _uses_adaptive_thinking(self, model: str) -> bool:
        model_id = (model or "").lower()
        return any(
            model_id.startswith(prefix) for prefix in self.ADAPTIVE_THINKING_MODELS
        )

    def _has_always_on_adaptive_thinking(self, model: str) -> bool:
        model_id = (model or "").lower()
        return any(
            model_id.startswith(prefix)
            for prefix in self.ALWAYS_ON_ADAPTIVE_THINKING_MODELS
        )

    def _has_adaptive_thinking_default_on(self, model: str) -> bool:
        model_id = (model or "").lower()
        return any(
            model_id.startswith(prefix)
            for prefix in self.ADAPTIVE_THINKING_DEFAULT_ON_MODELS
        )

    def _supports_task_budget(self, model: str) -> bool:
        model_id = (model or "").lower()
        return any(
            model_id.startswith(prefix) for prefix in self.TASK_BUDGET_SUPPORTED_MODELS
        )

    def _uses_between_tools_thinking_off(self, model: str) -> bool:
        model_id = (model or "").lower()
        return any(
            model_id.startswith(prefix)
            for prefix in self.BETWEEN_TOOLS_THINKING_OFF_MODELS
        )

    def _enforces_disabled_thinking_effort_cap(self, model: str) -> bool:
        model_id = (model or "").lower()
        return any(
            model_id.startswith(prefix)
            for prefix in self.DISABLED_THINKING_EFFORT_CAP_MODELS
        )

    def _predefined_model_has_parameter(self, model: str, parameter_name: str) -> bool:
        for model_schema in self.model_schemas:
            if model_schema.model != model:
                continue
            return any(
                rule.name == parameter_name for rule in model_schema.parameter_rules
            )
        return False

    def _resolve_prompt_cache_ttl(
        self,
        model: str,
        model_parameters: dict[str, Any],
    ) -> Optional[str]:
        ttl = model_parameters.pop(self.PROMPT_CACHING_TTL_PARAMETER, None)
        if not self._predefined_model_has_parameter(
            model, self.PROMPT_CACHING_TTL_PARAMETER
        ):
            return None
        if isinstance(ttl, str) and ttl in self.VALID_PROMPT_CACHING_TTLS:
            return ttl
        return None

    def _cache_control(self) -> dict[str, str]:
        cache_control = {"type": PromptCachingHandler.CACHE_CONTROL_TYPE}
        if self._prompt_cache_ttl:
            cache_control["ttl"] = self._prompt_cache_ttl
        return cache_control

    def _cache_write_fallback_multiplier(self) -> float:
        if self._prompt_cache_ttl == "1h":
            return PromptCachingHandler.CACHE_WRITE_1H_MULTIPLIER
        return PromptCachingHandler.CACHE_WRITE_5M_MULTIPLIER

    @staticmethod
    def _cache_read_multiplier(model: str) -> float:
        model_id = (model or "").lower()
        if model_id in {
            "claude-fable-5-1",
            "claude-mythos-5-1",
            "claude-fable-5-2",
            "claude-mythos-5-2",
        }:
            return 0.025
        if model_id in ("claude-opus-5-5", "claude-sonnet-5-5"):
            return 0.05
        return PromptCachingHandler.CACHE_READ_MULTIPLIER

    def _usage_with_cache(
        self,
        model: str,
        credentials: dict,
        reported: Usage,
        *,
        stop_reason: str | None,
        stop_details: RefusalStopDetails | None,
        has_content: bool,
    ) -> LLMUsage:
        reads = reported.cache_read_input_tokens or 0
        writes_5m, writes_1h = self._get_cache_creation_input_tokens_by_ttl(reported)
        writes = reported.cache_creation_input_tokens
        if writes is None:
            writes = writes_5m + writes_1h
        elif writes != writes_5m + writes_1h:
            # A cumulative delta can replace the total without repeating the TTL breakdown.
            writes_5m = writes_1h = 0
        input_tokens = reported.input_tokens + reads + writes

        # https://platform.claude.com/docs/en/build-with-claude/refusals-and-fallback#how-refusals-are-billed
        unbilled = (
            stop_reason == "refusal"
            and not has_content
            and getattr(stop_details, "category", None)
            not in {"bio", "frontier_llm", "reasoning_extraction"}
        )
        # https://platform.claude.com/docs/en/about-claude/pricing
        multiplier = Decimal(0 if unbilled else 1)
        if reported.speed == "fast" and model in {
            "claude-fable-5-2",
            "claude-mythos-5-2",
            "claude-opus-5-5",
            "claude-opus-5",
            "claude-opus-4-8",
        }:
            multiplier *= 2
        if reported.inference_geo == "us":
            version = re.match(r"^claude-[a-z]+-(\d+)(?:-(\d{1,2}))?(?:-|$)", model)
            if version and (int(version[1]), int(version[2] or 0)) >= (4, 6):
                multiplier *= Decimal("1.1")
        if model == "claude-haiku-5-5" and input_tokens > 100_000:
            multiplier *= 5

        adjusted = PromptCachingHandler.calc_adjusted_prompt_tokens(
            reported.input_tokens,
            writes,
            reads,
            writes_5m,
            writes_1h,
            self._cache_write_fallback_multiplier(),
            self._cache_read_multiplier(model),
        )
        if (
            model in {"claude-fable-5-2", "claude-mythos-5-2", "claude-mythos-5-1"}
            or multiplier != 1
        ):
            # Hosted billing consumes the cache-weighted count even when
            # the price below needs more precision or a model-specific rate.
            usage = super()._calc_response_usage(
                model,
                credentials,
                adjusted
                if _strict_usage.strict_actual_usage(credentials)
                else input_tokens,
                reported.output_tokens,
            )
            if writes_5m or writes_1h:
                write_cost = writes_5m * Decimal("1.25") + writes_1h * 2
            else:
                write_cost = writes * Decimal(
                    str(self._cache_write_fallback_multiplier())
                )
            billable = (
                reported.input_tokens
                + write_cost
                + reads * Decimal(str(self._cache_read_multiplier(model)))
            )
            usage.prompt_price = (
                billable * usage.prompt_unit_price * usage.prompt_price_unit
            )
        else:
            usage = super()._calc_response_usage(
                model, credentials, adjusted, reported.output_tokens
            )

        usage.prompt_unit_price *= multiplier
        usage.completion_unit_price *= multiplier
        usage.prompt_price *= multiplier
        usage.completion_price *= multiplier
        usage.total_price = usage.prompt_price + usage.completion_price
        return usage

    @staticmethod
    def _get_cache_creation_input_tokens_by_ttl(usage: Any) -> tuple[int, int]:
        cache_creation = getattr(usage, "cache_creation", None)
        if not cache_creation:
            return 0, 0
        if isinstance(cache_creation, Mapping):
            return (
                int(cache_creation.get("ephemeral_5m_input_tokens") or 0),
                int(cache_creation.get("ephemeral_1h_input_tokens") or 0),
            )
        return (
            int(getattr(cache_creation, "ephemeral_5m_input_tokens", 0) or 0),
            int(getattr(cache_creation, "ephemeral_1h_input_tokens", 0) or 0),
        )

    def get_customizable_model_schema(
        self, model: str, credentials: dict
    ) -> Optional[AIModelEntity]:
        """
        Return schema for a custom model name entered by the user.
        This allows users to use any Anthropic-compatible model name
        (e.g. from third-party proxies) without being limited to predefined models.
        """
        uses_adaptive_thinking = self._uses_adaptive_thinking(model)
        always_on_adaptive_thinking = self._has_always_on_adaptive_thinking(model)

        parameter_rules: list[ParameterRule] = [
            ParameterRule(
                name="max_tokens",
                use_template="max_tokens",
                default=4096,
                min=1,
                max=int(credentials.get("max_tokens", 128000)),
                label=I18nObject(en_us="Max Tokens", zh_hans="最大标记"),
                type=ParameterType.INT,
            ),
        ]

        if not always_on_adaptive_thinking:
            parameter_rules.append(
                ParameterRule(
                    name="thinking",
                    label=I18nObject(en_us="Thinking Mode", zh_hans="推理模式"),
                    type=ParameterType.BOOLEAN,
                    default=False,
                )
            )

        if uses_adaptive_thinking:
            # These models use adaptive thinking + output_config(effort/task_budget).
            # temperature/top_p/top_k/thinking_budget are rejected with 400.
            parameter_rules.extend(
                [
                    ParameterRule(
                        name="thinking_display",
                        label=I18nObject(
                            en_us="Thinking Display", zh_hans="推理内容展示"
                        ),
                        type=ParameterType.STRING,
                        default="summarized",
                        options=["omitted", "summarized"],
                    ),
                    ParameterRule(
                        name="effort",
                        label=I18nObject(en_us="Effort", zh_hans="推理投入等级"),
                        type=ParameterType.STRING,
                        default=(
                            "medium"
                            if model.lower() == "claude-opus-5-5"
                            or model.lower().startswith("claude-haiku-5")
                            else "high"
                        ),
                        options=["low", "medium", "high", "xhigh", "max"],
                    ),
                    ParameterRule(
                        name="task_budget",
                        label=I18nObject(
                            en_us="Task Budget (beta)", zh_hans="任务预算 (beta)"
                        ),
                        type=ParameterType.INT,
                        default=0,
                        min=0,
                        max=1000000,
                    ),
                ]
            )
        else:
            parameter_rules.extend(
                [
                    ParameterRule(
                        name="temperature",
                        use_template="temperature",
                        label=I18nObject(en_us="Temperature", zh_hans="温度"),
                        type=ParameterType.FLOAT,
                    ),
                    ParameterRule(
                        name="top_p",
                        use_template="top_p",
                        label=I18nObject(en_us="Top P", zh_hans="Top P"),
                        type=ParameterType.FLOAT,
                    ),
                    ParameterRule(
                        name="top_k",
                        label=I18nObject(en_us="Top K", zh_hans="取样数量"),
                        type=ParameterType.INT,
                    ),
                    ParameterRule(
                        name="thinking_budget",
                        label=I18nObject(en_us="Thinking Budget", zh_hans="推理预算"),
                        type=ParameterType.INT,
                        default=1024,
                        min=1024,
                        max=128000,
                    ),
                ]
            )

        return AIModelEntity(
            model=model,
            label=I18nObject(en_us=model, zh_hans=model),
            model_type=ModelType.LLM,
            features=[
                ModelFeature.AGENT_THOUGHT,
                ModelFeature.VISION,
                ModelFeature.TOOL_CALL,
                ModelFeature.STREAM_TOOL_CALL,
            ],
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            model_properties={
                ModelPropertyKey.CONTEXT_SIZE: int(
                    credentials.get("context_size", 200000)
                ),
                ModelPropertyKey.MODE: LLMMode.CHAT.value,
            },
            parameter_rules=parameter_rules,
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
    ) -> Union[LLMResult, Generator]:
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

    def _transform_invoke_error(self, error: Exception) -> InvokeError:
        if isinstance(error, InvokeError):
            return error
        return super()._transform_invoke_error(error)

    def _chat_generate(
        self,
        *,
        model: str,
        credentials: dict[str, Any],
        prompt_messages: Sequence[PromptMessage],
        model_parameters: dict[str, Any],
        tools: Optional[list[PromptMessageTool]] = None,
        stop: Optional[Sequence[str]] = None,
        stream: bool = True,
        user: Optional[str] = None,
    ) -> Union[LLMResult, Generator]:
        strict = _strict_usage.strict_actual_usage(credentials)
        model_parameters.pop(_strict_usage.STRICT_ACTUAL_USAGE_KEY, None)
        if strict:
            model_parameters.pop("extra_headers", None)
            model_parameters.pop("api_key", None)
        if isinstance(model_parameters.get("extra_body"), dict):
            model_parameters["extra_body"] = {
                k: v
                for k, v in model_parameters["extra_body"].items()
                if k != _strict_usage.STRICT_ACTUAL_USAGE_KEY
            }
        extra_model_kwargs: dict[str, Any] = {}
        extra_headers = {}

        credentials_kwargs = self._to_credential_kwargs(credentials)
        client = Anthropic(**credentials_kwargs)

        if "max_tokens_to_sample" in model_parameters:
            model_parameters["max_tokens"] = model_parameters.pop(
                "max_tokens_to_sample"
            )

        thinking_was_set = "thinking" in model_parameters
        thinking = model_parameters.pop("thinking", False)
        thinking_budget = model_parameters.pop("thinking_budget", 1024)
        uses_adaptive_thinking = self._uses_adaptive_thinking(model)
        always_on_adaptive_thinking = self._has_always_on_adaptive_thinking(model)
        adaptive_thinking_default_on = self._has_adaptive_thinking_default_on(model)
        thinking_display = model_parameters.pop(
            "thinking_display",
            "omitted" if uses_adaptive_thinking else "summarized",
        )
        effort = model_parameters.pop("effort", None)
        task_budget = int(model_parameters.pop("task_budget", 0) or 0)
        context_1m = model_parameters.pop("context_1m", False)

        if uses_adaptive_thinking:
            # These models reject non-default sampling params with 400; drop unconditionally.
            for key in ("temperature", "top_p", "top_k"):
                model_parameters.pop(key, None)

            disabling_thinking = False
            if always_on_adaptive_thinking:
                # Opus 5.5/Fable/Mythos: adaptive thinking cannot be disabled.
                extra_model_kwargs["thinking"] = {
                    "type": "adaptive",
                    "display": thinking_display or "omitted",
                }
            elif thinking:
                # User enabled thinking: run adaptive and surface reasoning.
                extra_model_kwargs["thinking"] = {
                    "type": "adaptive",
                    "display": thinking_display or "omitted",
                }
            elif thinking_was_set and self._uses_between_tools_thinking_off(model):
                # Sonnet 5.5: thinking.type=disabled is rejected with a 400 that
                # points to between_tools. Send exactly {"type": "between_tools"}:
                # display/budget_tokens/block_binding alongside it also return 400.
                # Must be checked before the adaptive-default-on branch because the
                # "claude-sonnet-5" prefix there also matches claude-sonnet-5-5.
                extra_model_kwargs["thinking"] = {"type": "between_tools"}
                disabling_thinking = True
            elif adaptive_thinking_default_on and thinking_was_set:
                # Sonnet 5 / Opus 5: thinking is on by default. An explicit false
                # turns it off; omitting the field uses the API's adaptive-on default.
                extra_model_kwargs["thinking"] = {"type": "disabled"}
                disabling_thinking = True
            # else: Opus 4.7/4.8 — thinking is off unless opted in; omit the field.

            # Opus 5+: thinking.type=disabled is rejected (400) when effort is xhigh
            # or max. Preserve the user's "thinking off" intent by clamping effort to
            # high (the maximum allowed with thinking disabled) so the request still
            # succeeds. See whats-new-opus-5 / migration-guide.
            if disabling_thinking and self._enforces_disabled_thinking_effort_cap(
                model
            ):
                if effort in ("xhigh", "max"):
                    logging.warning(
                        f"Model {model} rejects thinking=disabled with "
                        f"effort={effort}; clamping effort to 'high' to avoid a 400."
                    )
                    effort = "high"

            output_config: dict[str, Any] = {}
            if effort:
                output_config["effort"] = effort
            if task_budget >= 20000 and self._supports_task_budget(model):
                output_config["task_budget"] = {
                    "type": "tokens",
                    "total": task_budget,
                }
                # task_budget is gated behind a beta header.
                extra_headers["anthropic-beta"] = (
                    extra_headers["anthropic-beta"] + ",task-budgets-2026-03-13"
                    if "anthropic-beta" in extra_headers
                    else "task-budgets-2026-03-13"
                )
            if output_config:
                extra_model_kwargs["output_config"] = output_config
        else:
            if thinking:
                extra_model_kwargs["thinking"] = {
                    "type": "enabled",
                    "budget_tokens": thinking_budget,
                }
                for key in ("temperature", "top_p", "top_k"):
                    model_parameters.pop(key, None)

        # Anthropic SDK 1.x removed sampling parameters from the generated
        # messages.create() signature. Older models (for example Sonnet 4.6)
        # still support them through the HTTP API, so forward the parameters
        # in extra_body after model/thinking capability filtering above.
        sampling_parameters = {
            key: model_parameters.pop(key)
            for key in ("temperature", "top_p", "top_k")
            if key in model_parameters
        }
        if sampling_parameters:
            extra_body = dict(model_parameters.pop("extra_body", {}) or {})
            extra_body.update(sampling_parameters)
            model_parameters["extra_body"] = extra_body

        # Native structured output: when Dify provides a JSON schema, send it via
        # output_config.format (API constrained decoding) instead of the code-fence
        # prompt hack. Merges with effort/task_budget set above for adaptive models.
        json_schema = self._parse_json_schema(model_parameters.pop("json_schema", None))
        if json_schema is not None:
            output_config = extra_model_kwargs.setdefault("output_config", {})
            output_config["format"] = {
                "type": "json_schema",
                "schema": json_schema,
            }

        # API version 2026-10-21 (the Anthropic SDK 2.x default) rejects
        # temperature/top_p/top_k with a 400 even at their default values,
        # while older models still honor them under 2023-06-01. The migration
        # guide's own remedy is to keep such requests on 2023-06-01. When
        # sampling parameters are forwarded for a model that accepts them,
        # pin the request to 2023-06-01 so explicitly configured sampling
        # keeps working after the SDK 2.x upgrade. output_config (structured
        # output / effort / task budget) requires the newer API version, so
        # when both apply the sampling parameters are dropped with a warning
        # instead of breaking the whole request.
        if sampling_parameters:
            if "output_config" not in extra_model_kwargs:
                extra_headers["anthropic-version"] = "2023-06-01"
            else:
                logging.warning(
                    "Model %s: dropping sampling parameters %s; the request "
                    "carries output_config, which requires API version "
                    "2026-10-21 (rejecting temperature/top_p/top_k).",
                    model,
                    sorted(sampling_parameters),
                )
                extra_body = model_parameters.pop("extra_body", {})
                for key in sampling_parameters:
                    extra_body.pop(key, None)
                if extra_body:
                    model_parameters["extra_body"] = extra_body

        # 1M context is GA / native on adaptive-thinking models here (no opt-in header). Older models
        # (e.g. Sonnet 4) still need the `context-1m-2025-08-07` beta header to opt in.
        if context_1m and not uses_adaptive_thinking:
            if "anthropic-beta" in extra_headers:
                extra_headers["anthropic-beta"] += ",context-1m-2025-08-07"
            else:
                extra_headers["anthropic-beta"] = "context-1m-2025-08-07"

        if model_parameters.get("extended_output", False):
            model_parameters.pop("extended_output", None)
            if "anthropic-beta" in extra_headers:
                extra_headers["anthropic-beta"] += ",output-128k-2025-02-19"
            else:
                extra_headers["anthropic-beta"] = "output-128k-2025-02-19"

        if stop:
            extra_model_kwargs["stop_sequences"] = stop
        if user:
            extra_model_kwargs["metadata"] = MetadataParam(user_id=user)
        # Optional: attach Dify app_id as request metadata. Default disabled;
        # opt-in via the enable_request_metadata credential. Merges into any
        # caller-supplied metadata (e.g. the user_id set above) rather than
        # overwriting it, and is a no-op when the feature is disabled or the
        # Dify session does not expose an app_id.
        apply_dify_metadata_if_enabled(extra_model_kwargs, credentials)
        # Extract caching flags early so _convert_prompt_messages can use them
        self._prompt_cache_ttl = self._resolve_prompt_cache_ttl(model, model_parameters)
        self._tool_cache_enabled = model_parameters.pop(
            "prompt_caching_tool_definitions", False
        )
        self._system_cache_enabled = model_parameters.pop(
            "prompt_caching_system_message", False
        )
        self._image_cache_enabled = model_parameters.pop("prompt_caching_images", False)
        self._document_cache_enabled = model_parameters.pop(
            "prompt_caching_documents", False
        )
        self._tool_results_cache_enabled = model_parameters.pop(
            "prompt_caching_tool_results", False
        )
        self._message_flow_cache_threshold = int(
            model_parameters.pop("prompt_caching_message_flow", 0) or 0
        )

        (system, prompt_message_dicts) = self._convert_prompt_messages(prompt_messages)
        if system:
            extra_model_kwargs["system"] = system

        # Helper to prune cache_control blocks to max 4 by priority
        def _prune_cache_blocks(payload: dict):
            # (priority, neg_length, neg_position, block_dict); blocks are recorded in the
            # order Anthropic renders them (tools, system, messages)
            blocks: list[tuple[int, int, int, dict]] = []

            # Helper to record
            def _record_block(d: dict, priority: int, length: int = 0):
                if "cache_control" in d:
                    blocks.append((priority, -length, -len(blocks), d))

            # 1. tools definitions
            for tool_def in payload.get("tools", []):
                if isinstance(tool_def, dict):
                    _record_block(tool_def, 4, 0)

            # 2. system blocks
            if isinstance(payload.get("system"), list):
                for block in payload["system"]:
                    if isinstance(block, dict):
                        text_len = 0
                        if block.get("type") == "text":
                            text_len = len(block.get("text", ""))
                        _record_block(block, 2, text_len)  # system priority 2

            # 3. message content blocks
            for msg in payload.get("messages", []):
                content = msg.get("content")
                if isinstance(content, list):
                    for block in content:
                        if not isinstance(block, dict):
                            continue
                        btype = block.get("type")
                        text_len = 0
                        if btype in {"image", "document"}:
                            pr = 1
                            if block.get("source", {}).get("type") == "base64":
                                text_len = len(block.get("source", {}).get("data", ""))
                        elif btype in {"tool_use", "tool_result"}:
                            pr = 4
                        else:
                            pr = 3  # text or others
                            if btype == "text":
                                text_len = len(block.get("text", ""))
                        _record_block(block, pr, text_len)

            # Sort by priority (lower number = higher priority), then by length descending,
            # then latest in the prompt first: caching is a prefix match, so a breakpoint
            # late in the request also covers everything before it
            blocks.sort(key=lambda x: (x[0], x[1], x[2]))

            if not strict and _debug_logging_enabled():
                logging.debug(f"Blocks: {blocks}")

            # Keep first 4
            for idx, (_, _, _, block_dict) in enumerate(blocks):
                if idx >= 4:
                    block_dict.pop("cache_control", None)

        def _sanitize_for_logging(data_structure: Any) -> Any:
            """Recursively truncate 'data' fields in a nested structure for logging."""
            if isinstance(data_structure, dict):
                loggable_data = copy.deepcopy(data_structure)
                for key, value in loggable_data.items():
                    if key == "data" and isinstance(value, str) and len(value) > 50:
                        loggable_data[key] = f"{value[:50]}...[truncated]"
                    else:
                        loggable_data[key] = _sanitize_for_logging(value)
                return loggable_data
            elif isinstance(data_structure, list):
                return [_sanitize_for_logging(item) for item in data_structure]
            else:
                return data_structure

        # Build preliminary request payload (without tools yet)
        request_payload = {
            "model": model,
            "messages": prompt_message_dicts,
            "stream": stream,
            "extra_headers": extra_headers,
            **model_parameters,
            **extra_model_kwargs,
        }

        # We will insert tools later; prune cache blocks after that just before send

        if model == "claude-3-5-sonnet-20240620":
            if model_parameters.get("max_tokens", 0) > 4096:
                extra_headers["anthropic-beta"] = "max-tokens-3-5-sonnet-2024-07-15"
        # Note: PDF (document) support is GA and no longer requires the
        # `pdfs-2024-09-25` beta header
        # (https://platform.claude.com/docs/en/build-with-claude/pdf-support).

        if tools:
            extra_model_kwargs["tools"] = [
                self._transform_tool_prompt(tool) for tool in tools
            ]

            # Log the transformed tools to verify cache_control is added
            if not strict and _debug_logging_enabled():
                logging.debug(
                    f"Anthropic API Tools: {json.dumps(extra_model_kwargs['tools'], indent=2)}"
                )

            request_payload["tools"] = extra_model_kwargs["tools"]

        _prune_cache_blocks(request_payload)

        if not strict and _debug_logging_enabled():
            loggable_request = _sanitize_for_logging(request_payload)
            logging.debug(
                f"Anthropic API Request: {json.dumps(loggable_request, indent=2)}"
            )
        if strict:
            response = _strict_usage.create_response(client, request_payload)
        else:
            response = client.messages.create(**request_payload)

        if stream:
            events = _message_events(response)
            return self._handle_chat_generate_stream_response(
                model,
                credentials,
                _strict_usage.guard_stream(events) if strict else events,
                prompt_messages,
            )

        if not strict and _debug_logging_enabled():
            logging.debug(
                f"Anthropic API Response: {response.model_dump_json(indent=2)}"
            )
        return self._handle_chat_generate_response(
            model, credentials, response, prompt_messages
        )

    @staticmethod
    def _parse_json_schema(raw: Any) -> Optional[dict[str, Any]]:
        """Parse the Dify-provided ``json_schema`` parameter into a schema dict.

        Accept a raw schema or Dify's ``{"schema": ..., "name": ...}``
        envelope, as a JSON string (ParameterType.TEXT) or dict. Returns
        ``None`` when no schema was provided.

        Raises:
            ValueError: if the value is not a valid non-empty JSON object.
        """
        if raw is None:
            return None
        if isinstance(raw, str):
            raw = raw.strip()
            if not raw:
                return None
            try:
                schema = json.loads(raw)
            except json.JSONDecodeError as ex:
                raise ValueError(f"Invalid json_schema: not valid JSON ({ex})") from ex
        elif isinstance(raw, dict):
            schema = raw
        else:
            raise ValueError(f"Unsupported json_schema type: {type(raw).__name__}")
        # Dify's native structured-output path wraps non-Gemini/Ollama schemas.
        # Match Dify's fixed name marker as well as the envelope's keys to
        # preserve raw schemas using "schema" and "name" as custom keywords.
        if (
            isinstance(schema, dict)
            and set(schema) == {"schema", "name"}
            and isinstance(schema["name"], str)
            and schema["name"] == "llm_response"
        ):
            schema = schema["schema"]
        if not isinstance(schema, dict) or not schema:
            raise ValueError("Invalid json_schema: must be a non-empty JSON object")
        return schema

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
        if model_parameters.get("response_format"):
            response_format = model_parameters["response_format"]
            # JSON mode with a user-provided schema uses the API's native structured
            # output (output_config.format, consumed in _chat_generate); the code-fence
            # prompt hack is unnecessary and would wrap the constrained JSON in fences.
            # Only None / blank strings count as "no schema", so that invalid values
            # still reach _parse_json_schema validation in _chat_generate.
            raw_json_schema = model_parameters.get("json_schema")
            # Any non-string value counts as provided (only blank strings mean
            # "no schema"), so invalid values always reach _parse_json_schema.
            has_json_schema = raw_json_schema is not None and (
                not isinstance(raw_json_schema, str) or bool(raw_json_schema.strip())
            )
            if not (response_format == "JSON" and has_json_schema):
                stop = stop or []
                self._transform_chat_json_prompts(
                    model=model,
                    credentials=credentials,
                    prompt_messages=prompt_messages,
                    model_parameters=model_parameters,
                    tools=tools,
                    stop=stop,
                    stream=stream,
                    user=user,
                    response_format=response_format,
                )
                if "json_schema" in model_parameters:
                    # Only JSON mode consumes json_schema (natively); drop it for other
                    # formats so it never reaches the API call.
                    model_parameters.pop("json_schema")
            model_parameters.pop("response_format")
        return self._invoke(
            model,
            credentials,
            prompt_messages,
            model_parameters,
            tools,
            stop,
            stream,
            user,
        )

    def _transform_tool_prompt(self, tool: PromptMessageTool) -> dict:
        """
        Transform tool prompt to Anthropic-compatible format, ensuring it matches JSON Schema draft 2020-12

        This method handles:
        1. Converting custom types to JSON Schema standard types
        2. Mapping options arrays to enum arrays
        3. Ensuring schema validity for Anthropic API requirements

        Args:
            tool: The tool prompt message with parameters to transform

        Returns:
            dict: A tool definition compatible with Anthropic API
        """
        # Make a deep copy to avoid modifying the original
        input_schema = json.loads(json.dumps(tool.parameters))

        # Fix any non-standard types in properties
        if "properties" in input_schema:
            for _, prop_config in input_schema["properties"].items():
                # Handle 'select' type conversion
                if prop_config.get("type") == "select":
                    prop_config["type"] = "string"

                    # Convert 'options' to 'enum' if needed
                    if "options" in prop_config and "enum" not in prop_config:
                        enum_values = [
                            option.get("value")
                            for option in prop_config["options"]
                            if "value" in option
                        ]
                        prop_config["enum"] = enum_values

                    # Handle case with neither options nor enum
                    if "enum" not in prop_config:
                        if "default" in prop_config:
                            default_value = prop_config["default"]
                            prop_config["enum"] = [default_value]
                        else:
                            # Rather than creating an empty enum that will fail validation,
                            # set a more appropriate default
                            prop_config["enum"] = [""]

        return {
            "name": tool.name,
            "description": tool.description,
            "input_schema": input_schema,
            **(
                {"cache_control": self._cache_control()}
                if getattr(self, "_tool_cache_enabled", False)
                else {}
            ),
        }

    def _transform_chat_json_prompts(
        self,
        model: str,
        credentials: dict,
        prompt_messages: list[PromptMessage],
        model_parameters: dict,
        tools: list[PromptMessageTool] | None = None,
        stop: list[str] | None = None,
        stream: bool = True,
        user: str | None = None,
        response_format: str = "JSON",
    ) -> None:
        """
        Transform json prompts
        """
        stop = stop or []
        if "```\n" not in stop:
            stop.append("```\n")
        if "\n```" not in stop:
            stop.append("\n```")
        # Adaptive-thinking models here reject assistant prefill with 400 — rely on system prompt only.
        supports_prefill = not self._uses_adaptive_thinking(model)

        if len(prompt_messages) > 0 and isinstance(
            prompt_messages[0], SystemPromptMessage
        ):
            prompt_messages[0] = SystemPromptMessage(
                content=ANTHROPIC_BLOCK_MODE_PROMPT.replace(
                    "{{instructions}}", str(prompt_messages[0].content)
                ).replace("{{block}}", response_format)
            )
            if supports_prefill:
                prompt_messages.append(
                    AssistantPromptMessage(content=f"\n```{response_format}")
                )
        else:
            prompt_messages.insert(
                0,
                SystemPromptMessage(
                    content=ANTHROPIC_BLOCK_MODE_PROMPT.replace(
                        "{{instructions}}",
                        f"Please output a valid {response_format} object.",
                    ).replace("{{block}}", response_format)
                ),
            )
            if supports_prefill:
                prompt_messages.append(
                    AssistantPromptMessage(content=f"\n```{response_format}")
                )

    def get_num_tokens(
        self,
        model: str,
        credentials: Mapping[str, Any],
        prompt_messages: Sequence[PromptMessage],
        tools: Optional[Sequence[PromptMessageTool]] = None,
    ) -> int:
        """
        Get number of tokens for given prompt messages

        :param model: model name
        :param credentials: model credentials
        :param prompt_messages: prompt messages
        :param tools: tools for tool calling
        :return:
        """
        credentials_kwargs = self._to_credential_kwargs(credentials)
        client = Anthropic(**credentials_kwargs)

        (system, prompt_message_dicts) = self._convert_prompt_messages(prompt_messages)

        if not prompt_message_dicts:
            prompt_message_dicts.append({"role": "user", "content": "Hello"})

        count_tokens_args: dict[str, Any] = {
            "model": model,
            "messages": prompt_message_dicts,
        }

        has_thinking_blocks = False
        for msg in prompt_message_dicts:
            if msg.get("role") == "assistant" and isinstance(msg.get("content"), list):
                for content_item in msg.get("content", []):
                    if isinstance(content_item, dict) and content_item.get("type") in [
                        "thinking",
                        "redacted_thinking",
                    ]:
                        has_thinking_blocks = True
                        break
            if has_thinking_blocks:
                break

        if has_thinking_blocks:
            if self._uses_adaptive_thinking(model):
                count_tokens_args["thinking"] = {"type": "adaptive"}
            else:
                count_tokens_args["thinking"] = {
                    "type": "enabled",
                    "budget_tokens": 4096,
                }

        if system:
            count_tokens_args["system"] = system

        if tools:
            count_tokens_args["tools"] = [
                self._transform_tool_prompt(tool) for tool in tools
            ]

        response = client.messages.count_tokens(**count_tokens_args)  # type: ignore[bad-argument-type]
        return response.input_tokens

    def validate_credentials(self, model: str, credentials: Mapping) -> None:
        """
        Validate model credentials

        :param model: model name
        :param credentials: model credentials
        :return:
        """
        try:
            self._chat_generate(
                model=model,
                credentials=dict(credentials),
                prompt_messages=[UserPromptMessage(content="ping")],
                model_parameters={"max_tokens": 20},
                stream=False,
            )
        except Exception as ex:
            raise CredentialsValidateFailedError(str(ex))

    def _handle_chat_generate_response(
        self,
        model: str,
        credentials: dict[str, Any],
        response: Message,
        prompt_messages: Sequence[PromptMessage],
    ) -> LLMResult:
        """
        Handle llm chat response with cache token adjustments for billing

        :param model: model name
        :param credentials: credentials
        :param response: response
        :param prompt_messages: prompt messages
        :return: llm response
        """

        assistant_prompt_message = AssistantPromptMessage(
            content="", tool_calls=[], opaque_body=_signed_content(response)
        )

        visible_content = []
        for content in response.content:
            if content.type == "text":
                visible_content.append(content.text)
            elif content.type == "thinking" and content.thinking:
                visible_content.extend((THINK_START, content.thinking, THINK_END))
            elif content.type == "tool_use":
                tool_call = AssistantPromptMessage.ToolCall(
                    id=content.id,
                    type="function",
                    function=AssistantPromptMessage.ToolCall.ToolCallFunction(
                        name=content.name, arguments=json.dumps(content.input)
                    ),
                )
                assistant_prompt_message.tool_calls.append(tool_call)
        assistant_prompt_message.content = "".join(visible_content)

        reported = getattr(response, "usage", None)
        if not reported:
            if _strict_usage.strict_actual_usage(credentials):
                raise InvokeBadRequestError(_strict_usage.MISSING_USAGE_MESSAGE)
            reported = Usage(
                input_tokens=self.get_num_tokens(
                    model=model,
                    credentials=credentials,
                    prompt_messages=prompt_messages,
                ),
                output_tokens=self.get_num_tokens(
                    model=model,
                    credentials=credentials,
                    prompt_messages=[assistant_prompt_message],
                ),
            )
        usage = self._usage_with_cache(
            model,
            credentials,
            reported,
            stop_reason=response.stop_reason,
            stop_details=response.stop_details,
            has_content=bool(response.content),
        )

        result = LLMResult(
            model=response.model,
            prompt_messages=list(prompt_messages),
            message=assistant_prompt_message,
            usage=usage,
        )
        return result

    def _handle_chat_generate_stream_response(
        self,
        model: str,
        credentials: dict[str, Any],
        response: Iterable[MessageStreamEvent],
        prompt_messages: Sequence[PromptMessage],
    ) -> Generator:
        """
        Handle llm chat stream response with token adjustments for caching
        """
        strict = _strict_usage.strict_actual_usage(credentials)
        return_model = model if strict else ""
        reported = None if strict else Usage(input_tokens=0, output_tokens=0)
        received_final_output = False
        finish_reason = None
        stop_details = None
        has_content = False
        index = 0
        tool_calls: list[AssistantPromptMessage.ToolCall] = []
        current_block_index = None
        # The think tag opens on the first non-empty thinking text, not at block start:
        # with display "omitted" the only thinking_delta is empty.
        think_open = False

        current_tool_name = None
        current_tool_id = None
        tool_params_by_id: dict[str, str] = {}

        for chunk in response:
            if not strict and _debug_logging_enabled():
                # SDK stop events include the entire completed block or message.
                include = (
                    {"type", "index"}
                    if chunk.type in {"content_block_stop", "message_stop"}
                    else None
                )
                logging.debug(
                    "Anthropic API Stream Response Chunk: %s",
                    chunk.model_dump_json(include=include),
                )
            if isinstance(chunk, MessageStartEvent):
                if chunk.message:
                    return_model = chunk.message.model or return_model
                    reported = chunk.message.usage
                    received_final_output = False
                    if strict and (reported is None or reported.input_tokens is None):
                        reported = None
                    has_content = bool(chunk.message.content)
            elif hasattr(chunk, "type") and chunk.type == "content_block_start":
                has_content = True
                if hasattr(chunk, "content_block"):
                    content_block = chunk.content_block

                    if getattr(content_block, "type", None) == "tool_use":
                        current_tool_name = getattr(content_block, "name", None)
                        current_tool_id = getattr(content_block, "id", None)

                        if current_tool_name and current_tool_id:
                            tool_params_by_id[current_tool_id] = ""
                            tool_call = AssistantPromptMessage.ToolCall(
                                id=current_tool_id,
                                type="function",
                                function=AssistantPromptMessage.ToolCall.ToolCallFunction(
                                    name=current_tool_name, arguments=""
                                ),
                            )

                            tool_calls.append(tool_call)
            elif isinstance(chunk, ContentBlockDeltaEvent):
                if (
                    hasattr(chunk.delta, "type")
                    and chunk.delta.type == "input_json_delta"
                ):
                    if hasattr(chunk.delta, "partial_json"):
                        partial_json = chunk.delta.partial_json
                        if (
                            partial_json
                            and current_tool_id
                            and current_tool_id in tool_params_by_id
                        ):
                            tool_params_by_id[current_tool_id] += partial_json

                            for tc in tool_calls:
                                if tc.id == current_tool_id:
                                    tc.function.arguments = tool_params_by_id[
                                        current_tool_id
                                    ]
                                    break

                if chunk.index != current_block_index:
                    if think_open:
                        think_open = False
                        assistant_prompt_message = AssistantPromptMessage(
                            content=THINK_END
                        )
                        yield LLMResultChunk(
                            model=return_model,
                            prompt_messages=prompt_messages,
                            delta=LLMResultChunkDelta(
                                index=current_block_index,
                                message=assistant_prompt_message,
                            ),
                        )

                    current_block_index = chunk.index
                    if (
                        hasattr(chunk.delta, "type")
                        and chunk.delta.type == "redacted_thinking"
                    ):
                        think_open = True
                        assistant_prompt_message = AssistantPromptMessage(
                            content=THINK_START
                        )
                        yield LLMResultChunk(
                            model=return_model,
                            prompt_messages=prompt_messages,
                            delta=LLMResultChunkDelta(
                                index=chunk.index, message=assistant_prompt_message
                            ),
                        )

                if hasattr(chunk.delta, "thinking"):
                    thinking_text = chunk.delta.thinking or ""
                    if thinking_text and not think_open:
                        think_open = True
                        yield LLMResultChunk(
                            model=return_model,
                            prompt_messages=prompt_messages,
                            delta=LLMResultChunkDelta(
                                index=chunk.index,
                                message=AssistantPromptMessage(content=THINK_START),
                            ),
                        )

                    assistant_prompt_message = AssistantPromptMessage(
                        content=thinking_text
                    )
                    index = chunk.index
                    yield LLMResultChunk(
                        model=return_model,
                        prompt_messages=prompt_messages,
                        delta=LLMResultChunkDelta(
                            index=chunk.index, message=assistant_prompt_message
                        ),
                    )
                elif (
                    hasattr(chunk.delta, "type")
                    and chunk.delta.type == "redacted_thinking"
                ):
                    redacted_msg = "[Some of Claude's thinking was automatically encrypted for safety reasons]"
                    assistant_prompt_message = AssistantPromptMessage(
                        content=redacted_msg
                    )
                    index = chunk.index
                    yield LLMResultChunk(
                        model=return_model,
                        prompt_messages=prompt_messages,
                        delta=LLMResultChunkDelta(
                            index=chunk.index, message=assistant_prompt_message
                        ),
                    )
                elif hasattr(chunk.delta, "text"):
                    chunk_text = chunk.delta.text or ""
                    assistant_prompt_message = AssistantPromptMessage(
                        content=chunk_text
                    )
                    index = chunk.index
                    yield LLMResultChunk(
                        model=return_model,
                        prompt_messages=prompt_messages,
                        delta=LLMResultChunkDelta(
                            index=chunk.index, message=assistant_prompt_message
                        ),
                    )
            elif isinstance(chunk, MessageDeltaEvent):
                # These counters replace earlier totals, including when a final value is zero.
                received_final_output = (
                    chunk.usage is not None and chunk.usage.output_tokens is not None
                )
                if reported is not None and (not strict or received_final_output):
                    reported = reported.model_copy(
                        update=chunk.usage.model_dump(exclude_none=True)
                    )
                finish_reason = chunk.delta.stop_reason
                stop_details = chunk.delta.stop_details
            elif isinstance(chunk, MessageStopEvent):
                if think_open:
                    think_open = False
                    assistant_prompt_message = AssistantPromptMessage(content=THINK_END)
                    yield LLMResultChunk(
                        model=return_model,
                        prompt_messages=prompt_messages,
                        delta=LLMResultChunkDelta(
                            index=current_block_index, message=assistant_prompt_message
                        ),
                    )

                fallback_params = tool_params_by_id.get(current_tool_id or "", "")
                if (
                    current_tool_name
                    and current_tool_id
                    and fallback_params
                    and not tool_calls
                ):
                    fallback_tool_call = AssistantPromptMessage.ToolCall(
                        id=current_tool_id,
                        type="function",
                        function=AssistantPromptMessage.ToolCall.ToolCallFunction(
                            name=current_tool_name, arguments=fallback_params
                        ),
                    )
                    tool_calls.append(fallback_tool_call)

                usage = None
                if strict and not finish_reason:
                    finish_reason = "stop"
                if reported is not None and (not strict or received_final_output):
                    usage = self._usage_with_cache(
                        model,
                        credentials,
                        reported,
                        stop_reason=finish_reason,
                        stop_details=stop_details,
                        has_content=has_content,
                    )
                for tool_call in tool_calls:
                    if not tool_call.function.arguments:
                        tool_call.function.arguments = "{}"
                yield LLMResultChunk(
                    model=return_model,
                    prompt_messages=prompt_messages,
                    delta=LLMResultChunkDelta(
                        index=index + 1,
                        message=AssistantPromptMessage(
                            content="",
                            tool_calls=tool_calls,
                            opaque_body=_signed_content(
                                getattr(chunk, "message", None)
                            ),
                        ),
                        finish_reason=finish_reason,
                        usage=usage,
                    ),
                )

    def _to_credential_kwargs(
        self, credentials: Mapping[str, Any]
    ) -> Mapping[str, Any]:
        """
        Transform credentials to kwargs for model instance

        :param credentials:
        :return:
        """
        credentials_kwargs = {
            "api_key": credentials["anthropic_api_key"],
            "timeout": Timeout(315.0, read=300.0, write=10.0, connect=5.0),
            "max_retries": 1,
        }
        default_headers: dict[str, str] = {}
        api_url = credentials.get("anthropic_api_url")
        if api_url:
            credentials_kwargs["base_url"] = api_url.rstrip("/")
            # Spoof the User-Agent if using a third-party proxy (non-official API)
            if "api.anthropic.com" not in api_url:
                default_headers["User-Agent"] = "python-httpx"
        # Identity-linked and service-account API keys are bound to a workspace
        # and are rejected with a 400 unless the request names that workspace.
        workspace_id = str(credentials.get("anthropic_workspace_id") or "").strip()
        if workspace_id:
            default_headers["anthropic-workspace-id"] = workspace_id
        if default_headers:
            credentials_kwargs["default_headers"] = default_headers

        return credentials_kwargs

    def _convert_prompt_messages(
        self, prompt_messages: Sequence[PromptMessage]
    ) -> tuple[Union[str, list[dict]], list[dict]]:
        """Convert prompt messages to dict list and system.

        This method processes different message types using a dispatch pattern,
        making the code more maintainable and following Fluent Python principles.
        """
        caching_handler = PromptCachingHandler(
            prompt_messages,
            enable_system_cache=self._system_cache_enabled,
            cache_control=self._cache_control(),
        )
        system = caching_handler.get_system_prompt()

        # Find the last user message index
        last_user_msg_index = -1
        for i in range(len(prompt_messages) - 1, -1, -1):
            if isinstance(prompt_messages[i], UserPromptMessage):
                last_user_msg_index = i
                break

        # Process messages using list comprehension with dispatch
        prompt_message_dicts = []
        for i, message in enumerate(prompt_messages):
            if not isinstance(message, SystemPromptMessage):
                is_last_user_message = (
                    isinstance(message, UserPromptMessage) and i == last_user_msg_index
                )
                for message_dict in self._process_message(
                    message, is_last_user_message
                ):
                    prompt_message_dicts.append(message_dict)

        # Merge consecutive assistant messages
        return system, self._merge_consecutive_assistant_messages(prompt_message_dicts)

    def _process_message(
        self, message: PromptMessage, is_last_user_message: bool = False
    ) -> list[dict]:
        """Process a single message and return list of message dicts.

        Uses single-dispatch pattern for extensibility.
        """
        # Dispatch based on message type
        if isinstance(message, UserPromptMessage):
            return [self._process_user_message(message, is_last_user_message)]
        elif isinstance(message, AssistantPromptMessage):
            return [self._process_assistant_message(message)]
        elif isinstance(message, ToolPromptMessage):
            return [self._process_tool_message(message)]
        else:
            raise ValueError(f"Unknown message type: {type(message).__name__}")

    def _process_user_message(
        self, message: UserPromptMessage, is_last_user_message: bool = False
    ) -> dict:
        """Process user message into API format."""
        if isinstance(message.content, str):
            return self._create_user_text_message(message.content)

        # Process content list
        content_parts = self._process_user_content_list(
            message.content or [], is_last_user_message
        )
        return {"role": "user", "content": content_parts}

    def _create_user_text_message(self, text: str) -> dict:
        """Create user message dict with optional caching."""
        if self._should_cache_text(text):
            return {
                "role": "user",
                "content": [
                    {
                        "type": "text",
                        "text": text,
                        "cache_control": self._cache_control(),
                    }
                ],
            }
        return {"role": "user", "content": text}

    def _process_user_content_list(
        self, content_list: list, is_last_user_message: bool = False
    ) -> list[dict]:
        """Process list of content items, maintaining order."""
        # Group content by type for proper ordering
        content_groups: dict[str, list[dict[str, Any]]] = {
            "document": [],
            "image": [],
            "text": [],
        }

        for content in content_list:
            if content.type == PromptMessageContentType.TEXT:
                content_groups["text"].append(
                    self._create_text_content(cast(TextPromptMessageContent, content))
                )
            elif content.type == PromptMessageContentType.IMAGE:
                content_groups["image"].append(
                    self._create_image_content(cast(ImagePromptMessageContent, content))
                )
            elif isinstance(content, DocumentPromptMessageContent):
                content_groups["document"].append(
                    self._create_document_content(content, is_last_user_message)
                )

        # Combine in the correct order: documents, images, text
        return (
            content_groups["document"]
            + content_groups["image"]
            + content_groups["text"]
        )

    def _create_text_content(self, content: TextPromptMessageContent) -> dict:
        """Create text content dict with optional caching."""
        result: dict[str, Any] = {"type": "text", "text": content.data}
        if self._should_cache_text(content.data):
            result["cache_control"] = self._cache_control()
        return result

    def _create_image_content(self, content: ImagePromptMessageContent) -> dict:
        """Create image content dict with base64 encoding."""
        mime_type, base64_data = self._process_image_data(content.data)

        # Validate mime type
        allowed_types = {"image/jpeg", "image/png", "image/gif", "image/webp"}
        if mime_type not in allowed_types:
            raise ValueError(
                f"Unsupported image type {mime_type}. "
                f"Allowed types: {', '.join(allowed_types)}"
            )

        result = {
            "type": "image",
            "source": {"type": "base64", "media_type": mime_type, "data": base64_data},
        }

        if self._image_cache_enabled:
            result["cache_control"] = self._cache_control()

        return result

    # Cap for URL-fetched images: fail early with a clear error instead of
    # bloating the request payload (base64 inflates size ~33%).
    MAX_IMAGE_FETCH_BYTES = 10 * 1024 * 1024

    def _process_image_data(self, data: str) -> tuple[str, str]:
        """Process image data from URL or data URI."""
        if data.startswith("data:"):
            # Extract from data URI
            header, encoded = data.split(";base64,", 1)
            mime_type = header.replace("data:", "")
            return mime_type, encoded

        # Fetch from URL
        url = data.strip()
        if not url.lower().startswith(("http://", "https://")):
            raise ValueError(
                f"Unsupported image URL scheme: only http(s) URLs are allowed ({data})"
            )
        try:
            # Bounded timeout (a hung URL must not block the worker indefinitely)
            # and no redirect following (the fetched host is exactly the one given).
            # stream=True + iter_content keeps memory bounded: a hostile server
            # cannot push more than ~MAX_IMAGE_FETCH_BYTES into the process.
            # The context manager guarantees the connection is released on every
            # exit path (early rejection, mid-stream cap, success).
            with requests.get(
                url,
                timeout=(5.0, 15.0),
                allow_redirects=False,
                stream=True,
            ) as response:
                response.raise_for_status()
                # raise_for_status only raises for >= 400: reject 3xx explicitly.
                if 300 <= response.status_code < 400:
                    raise ValueError("Redirect responses are not allowed")

                length = int(response.headers.get("Content-Length") or 0)
                if length > self.MAX_IMAGE_FETCH_BYTES:
                    raise ValueError(
                        f"Image exceeds the {self.MAX_IMAGE_FETCH_BYTES // (1024 * 1024)} MB limit"
                    )

                chunks: list[bytes] = []
                received = 0
                for chunk in response.iter_content(chunk_size=64 * 1024):
                    received += len(chunk)
                    if received > self.MAX_IMAGE_FETCH_BYTES:
                        raise ValueError(
                            f"Image exceeds the {self.MAX_IMAGE_FETCH_BYTES // (1024 * 1024)} MB limit"
                        )
                    chunks.append(chunk)
                content = b"".join(chunks)

                with Image.open(io.BytesIO(content)) as img:
                    img_format = (
                        img.format or "jpeg"
                    )  # Default to jpeg if format is None
                    mime_type = f"image/{img_format.lower()}"

            base64_data = base64.b64encode(content).decode("utf-8")
            return mime_type, base64_data

        except Exception as ex:
            raise ValueError(f"Failed to fetch image from {data}: {ex}") from ex

    def _create_document_content(
        self, content: DocumentPromptMessageContent, is_last_user_message: bool = False
    ) -> dict:
        """Create document content dict."""
        if content.mime_type != "application/pdf":
            # If this is from the last user message, raise an error
            if is_last_user_message:
                raise ValueError(
                    f"Unsupported document type {content.mime_type}. "
                    "Only application/pdf is supported."
                )
            # Otherwise, replace with a text description
            else:
                # Extract filename if available from content metadata
                filename = getattr(content, "filename", "document")
                return {
                    "type": "text",
                    "text": f"[Unsupported document: {filename} ({content.mime_type})]",
                }

        result = {
            "type": "document",
            "source": {
                "type": "base64",
                "media_type": content.mime_type,
                "data": content.base64_data,
            },
        }

        if self._document_cache_enabled:
            result["cache_control"] = self._cache_control()

        return result

    def _process_assistant_message(self, message: AssistantPromptMessage) -> dict:
        if isinstance(message.opaque_body, dict):
            blocks = message.opaque_body.get("anthropic_content")
            if isinstance(blocks, list) and all(
                isinstance(block, dict) for block in blocks
            ):
                content = copy.deepcopy(blocks)
                for block in content:
                    if (
                        block.get("type") == "text"
                        and isinstance(block.get("text"), str)
                        and self._should_cache_text(block["text"])
                    ) or (
                        block.get("type") == "tool_use"
                        and self._tool_results_cache_enabled
                    ):
                        block["cache_control"] = self._cache_control()
                return {"role": "assistant", "content": content}
        content = []
        # Dify stores assistant text and tool calls separately; Anthropic expects the next
        # user tool_result message to immediately follow the assistant tool_use turn.
        # Keep assistant prose before tool_use so no text lands between tool_use and tool_result.
        # https://platform.claude.com/docs/en/agents-and-tools/tool-use/handle-tool-calls
        content.extend(self._create_assistant_text_contents(message))
        if message.tool_calls:
            content.extend(
                self._create_tool_use_content(tool_call)
                for tool_call in message.tool_calls
            )

        return {"role": "assistant", "content": content}

    def _create_assistant_text_contents(
        self, message: AssistantPromptMessage
    ) -> list[dict]:
        if not message.content:
            return []

        if isinstance(message.content, str):
            return [self._create_assistant_text_content(message.content)]

        return [
            self._create_assistant_text_content(content.data)
            for content in message.content
            if isinstance(content, TextPromptMessageContent)
        ]

    def _create_tool_use_content(
        self, tool_call: AssistantPromptMessage.ToolCall
    ) -> dict:
        """Create tool use content dict."""
        result = {
            "type": "tool_use",
            "id": tool_call.id,
            "name": tool_call.function.name,
            "input": json.loads(tool_call.function.arguments),
        }

        if self._tool_results_cache_enabled:
            result["cache_control"] = self._cache_control()

        return result

    def _create_assistant_text_content(self, text: str) -> dict:
        """Create assistant text content with optional caching."""
        if self._should_cache_text(text):
            return {
                "type": "text",
                "text": text,
                "cache_control": self._cache_control(),
            }
        return {"type": "text", "text": text}

    def _process_tool_message(self, message: ToolPromptMessage) -> dict:
        """Process tool result message."""
        tool_result_content: dict[str, Any] = {
            "type": "tool_result",
            "tool_use_id": message.tool_call_id,
            "content": message.content,
        }

        if self._tool_results_cache_enabled:
            tool_result_content["cache_control"] = self._cache_control()

        return {"role": "user", "content": [tool_result_content]}

    def _should_cache_text(self, text: str) -> bool:
        """Determine if text should be cached based on word count."""
        return (
            self._message_flow_cache_threshold > 0
            and len(text.split()) >= self._message_flow_cache_threshold
        )

    def _merge_consecutive_assistant_messages(self, messages: list[dict]) -> list[dict]:
        """Merge consecutive assistant messages to avoid API errors."""
        if not messages:
            return messages

        merged: list[dict] = []
        for message in messages:
            if (
                merged
                and merged[-1]["role"] == "assistant"
                and message["role"] == "assistant"
            ):
                # Merge content
                merged[-1]["content"].extend(message["content"])
            else:
                merged.append(message)

        return merged

    def _convert_one_message_to_text(self, message: PromptMessage) -> str:
        """
        Convert a single message to a string.

        :param message: PromptMessage to convert.
        :return: String representation of the message.
        """
        human_prompt = "\n\nHuman:"
        ai_prompt = "\n\nAssistant:"
        content = message.content
        if isinstance(message, UserPromptMessage):
            message_text = f"{human_prompt} {content}"
            if not isinstance(message.content, list):
                message_text = f"{ai_prompt} {content}"
            else:
                message_text = ""
                for sub_message in message.content:
                    if sub_message.type == PromptMessageContentType.TEXT:
                        message_text += f"{human_prompt} {sub_message.data}"
                    elif sub_message.type == PromptMessageContentType.IMAGE:
                        message_text += f"{human_prompt} [IMAGE]"
        elif isinstance(message, AssistantPromptMessage):
            if isinstance(message.content, list):
                message_text = ""
                for sub_message in message.content:
                    if sub_message.type == PromptMessageContentType.TEXT:
                        message_text += f"{ai_prompt} {sub_message.data}"
                    elif sub_message.type == PromptMessageContentType.IMAGE:
                        message_text += f"{ai_prompt} [IMAGE]"
            else:
                message_text = f"{ai_prompt} {content}"
        elif isinstance(message, SystemPromptMessage):
            if isinstance(content, str):
                message_text = content
            else:
                message_text = str(content)
        elif isinstance(message, ToolPromptMessage):
            message_text = f"{human_prompt} {message.content}"
        else:
            raise ValueError(f"Got unknown type {message}")
        return message_text

    def _convert_messages_to_prompt_anthropic(
        self, messages: Sequence[PromptMessage]
    ) -> str:
        """
        Format a list of messages into a full prompt for the Anthropic model

        :param messages: List of PromptMessage to combine.
        :return: Combined string with necessary human_prompt and ai_prompt tags.
        """
        if not messages:
            return ""
        messages = list(messages)
        if not isinstance(messages[-1], AssistantPromptMessage):
            messages.append(AssistantPromptMessage(content=""))
        text = "".join(
            (self._convert_one_message_to_text(message) for message in messages)
        )
        return text.rstrip()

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
            InvokeConnectionError: [
                anthropic.APIConnectionError,
                anthropic.APITimeoutError,
            ],
            InvokeServerUnavailableError: [
                anthropic.InternalServerError,
                # 529 Overloaded is a server-side capacity error, not a client error.
                anthropic.OverloadedError,
            ],
            InvokeRateLimitError: [anthropic.RateLimitError],
            InvokeAuthorizationError: [
                anthropic.AuthenticationError,
                anthropic.PermissionDeniedError,
            ],
            InvokeBadRequestError: [
                anthropic.BadRequestError,
                anthropic.NotFoundError,
                anthropic.UnprocessableEntityError,
                anthropic.APIError,
            ],
        }
