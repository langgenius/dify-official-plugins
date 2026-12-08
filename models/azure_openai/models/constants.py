import re
from typing import Any

from dify_plugin.entities.model import (
    PARAMETER_RULE_TEMPLATE,
    AIModelEntity,
    DefaultParameterName,
    FetchFrom,
    I18nObject,
    ModelFeature,
    ModelPropertyKey,
    ModelType,
    ParameterRule,
    PriceConfig,
)
from dify_plugin.entities.model.llm import LLMMode
from pydantic import BaseModel

AZURE_OPENAI_API_VERSION = "2025-04-01-preview"

AZURE_DEFAULT_PARAM_SEED_HELP = I18nObject(
    zh_hans="如果指定，模型将尽最大努力进行确定性采样，使得重复的具有相同种子和参数的请求应该返回相同的结果。不能保证确定性，"
    "您应该参考 system_fingerprint 响应参数来监视变化。",
    en_us="If specified, model will make a best effort to sample deterministically,"
    " such that repeated requests with the same seed and parameters should return the same result."
    " Determinism is not guaranteed, and you should refer to the system_fingerprint response parameter"
    " to monitor changes in the backend.",
)


def _is_gpt_5plus(base_model_name: str) -> bool:
    """True for gpt-5.x/gpt-6.x/... generations (>= 5).

    Parses the numeric generation so ``gpt-10`` also routes correctly.
    Azure's GPT-3.5 naming convention drops the dot (``gpt-35-turbo``), so
    the ``gpt-35`` prefix is excluded explicitly (35 >= 5 would otherwise
    classify it as a gpt-5+ generation).
    """
    name = (base_model_name or "").lower()
    if name.startswith("gpt-35"):
        return False
    match = re.match(r"^gpt-(\d+)(?:[.\-]|$)", name)
    return bool(match) and int(match.group(1)) >= 5


def _is_gpt_6plus(base_model_name: str) -> bool:
    """True for gpt-6.x/gpt-7.x/... generations (>= 6), case-insensitive."""
    name = (base_model_name or "").lower()
    if name.startswith("gpt-35"):
        return False
    match = re.match(r"^gpt-(\d+)(?:[.\-]|$)", name)
    return bool(match) and int(match.group(1)) >= 6


# GPT-6 families that reject ``reasoning_effort`` "none" (Azure reasoning
# matrix). gpt-6-sol/gpt-6-luna (and gpt-6.1-terra) accept "none", so the
# rejection must be an explicit allowlist, never a generic "gpt-6+" check.
REASONING_EFFORT_NONE_UNSUPPORTED_MODELS = frozenset(
    {"gpt-6-astra", "gpt-6.1-sol", "gpt-6.2-astra", "gpt-6.2-sol"}
)


def _is_o_pro_series(base_model_name: str) -> bool:
    """True for the Responses-only ``oN-pro`` families (o1-pro, o3-pro, ...).

    OpenAI exposes these pro variants through the Responses API only (Chat
    Completions is unsupported). Version-agnostic so future ``o5-pro`` is
    covered; the trailing boundary (``-`` or ``.`` or end) prevents matching
    deployments like ``o1-proxy``. Case-insensitive and None-safe.
    """
    name = (base_model_name or "").strip().lower()
    return re.match(r"^o\d+-pro(?:[.\-]|$)", name) is not None


def uses_responses_api(base_model_name: str) -> bool:
    """
    Determine if the model should use the Responses API.

    1. Models with "codex" in the base name
    2. Responses-only ``oN-pro`` families (e.g. o1-pro, o3-pro)
    3. gpt-5+ models (excluding chat and codex variants which use different APIs)

    The generation checks are version-agnostic (``gpt-5`` through ``gpt-N``,
    ``oN-pro``) so new generations are routed correctly before a curated entry
    lands in ``LLM_BASE_MODELS``. Case-insensitive and None-safe.
    """
    name = (base_model_name or "").lower()
    if _is_o_pro_series(name):
        return True
    return "codex" in name or (
        _is_gpt_5plus(name) and "chat" not in name and "codex" not in name
    )


def _get_max_tokens(default: int, min_val: int, max_val: int) -> ParameterRule:
    rule = ParameterRule(
        name="max_tokens",
        **PARAMETER_RULE_TEMPLATE[DefaultParameterName.MAX_TOKENS],
    )
    rule.default = default
    rule.min = min_val
    rule.max = max_val
    return rule


def _get_o1_max_tokens(default: int, min_val: int, max_val: int) -> ParameterRule:
    rule = ParameterRule(
        name="max_completion_tokens",
        **PARAMETER_RULE_TEMPLATE[DefaultParameterName.MAX_TOKENS],
    )
    rule.default = default
    rule.min = min_val
    rule.max = max_val
    return rule


class AzureBaseModel(BaseModel):
    base_model_name: str
    entity: AIModelEntity

    # Additional parameters to be passed to the model invocation API for each base model.
    # This allows model-specific required parameters (e.g., chunking_strategy) to be defined
    # per base model without modifying the invocation logic.
    # NOTE: Currently, this field is only used in the Speech-to-Text (STT) model implementation.
    extra_invoke_params: dict[str, Any] = {}


def _web_search_parameter_rules() -> list[ParameterRule]:
    return [
        ParameterRule(
            name="enable_web_search",
            label=I18nObject(zh_hans="启用 Web 搜索", en_us="Enable Web Search"),
            type="boolean",
            help=I18nObject(
                zh_hans="启用 Azure OpenAI Responses API 原生 web_search 工具。",
                en_us="Enable the native web_search tool in Azure OpenAI Responses API.",
            ),
            required=False,
            default=False,
        ),
        ParameterRule(
            name="web_search_user_country",
            label=I18nObject(zh_hans="搜索国家/地区", en_us="Web Search Country"),
            type="string",
            help=I18nObject(
                zh_hans="可选，两位 ISO 国家/地区代码（例如 US、JP）。",
                en_us="Optional two-letter ISO country code (for example, US or JP).",
            ),
            required=False,
        ),
        ParameterRule(
            name="web_search_allowed_domains",
            label=I18nObject(zh_hans="允许域名", en_us="Allowed Domains"),
            type="text",
            help=I18nObject(
                zh_hans="可选，允许搜索的域名列表。支持逗号或换行分隔。",
                en_us="Optional allowlist of domains for web search. Use commas or new lines as separators.",
            ),
            required=False,
        ),
        ParameterRule(
            name="web_search_include_sources",
            label=I18nObject(zh_hans="包含来源元数据", en_us="Include Source Metadata"),
            type="boolean",
            help=I18nObject(
                zh_hans="启用后会请求返回 web_search_call.action.sources，以便在响应中包含搜索来源信息（如 URL 和标题）。",
                en_us=(
                    'When enabled, the request includes include=["web_search_call.action.sources"], '
                    "which asks Azure to return web search source metadata (for example URL/title)."
                ),
            ),
            required=False,
            default=False,
        ),
    ]


LLM_BASE_MODELS = [
    AzureBaseModel(
        base_model_name="gpt-4o-audio-preview",
        entity=AIModelEntity(
            model="gpt-4o-audio-preview",
            label=I18nObject(
                zh_hans="gpt-4o-audio-preview",
                en_us="gpt-4o-audio-preview",
            ),
            model_type=ModelType.LLM,
            features=[
                ModelFeature.MULTI_TOOL_CALL,
                ModelFeature.AGENT_THOUGHT,
                ModelFeature.STREAM_TOOL_CALL,
                ModelFeature.AUDIO,
            ],
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            model_properties={
                ModelPropertyKey.MODE: LLMMode.CHAT.value,
                ModelPropertyKey.CONTEXT_SIZE: 128000,
            },
            parameter_rules=[
                ParameterRule(
                    name="temperature",
                    use_template="temperature",
                ),
                ParameterRule(
                    name="top_p",
                    use_template="top_p",
                ),
                ParameterRule(
                    name="presence_penalty",
                    use_template="presence_penalty",
                ),
                ParameterRule(
                    name="frequency_penalty",
                    use_template="frequency_penalty",
                ),
                ParameterRule(
                    name="max_tokens",
                    use_template="max_tokens",
                    default=4096,
                    min=1,
                    max=16384,
                ),
                ParameterRule(
                    name="response_format",
                    label=I18nObject(
                        zh_hans="回复格式",
                        en_us="Response Format",
                    ),
                    type="string",
                    help=I18nObject(
                        zh_hans="指定模型必须输出的格式",
                        en_us="specifying the format that the model must output",
                    ),
                    required=False,
                    options=["text", "json_object"],
                ),
            ],
            pricing=PriceConfig(
                input=2.75,
                output=11.00,
                unit=0.000001,
                currency="USD",
            ),
        ),
    ),
    AzureBaseModel(
        base_model_name="gpt-35-turbo",
        entity=AIModelEntity(
            model="fake-deployment-name",
            label=I18nObject(
                en_us="fake-deployment-name-label",
            ),
            model_type=ModelType.LLM,
            features=[
                ModelFeature.AGENT_THOUGHT,
                ModelFeature.MULTI_TOOL_CALL,
                ModelFeature.STREAM_TOOL_CALL,
            ],
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            model_properties={
                ModelPropertyKey.MODE: LLMMode.CHAT.value,
                ModelPropertyKey.CONTEXT_SIZE: 16385,
            },
            parameter_rules=[
                ParameterRule(
                    name="temperature",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.TEMPERATURE],
                ),
                ParameterRule(
                    name="top_p",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.TOP_P],
                ),
                ParameterRule(
                    name="presence_penalty",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.PRESENCE_PENALTY],
                ),
                ParameterRule(
                    name="frequency_penalty",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.FREQUENCY_PENALTY],
                ),
                _get_max_tokens(default=512, min_val=1, max_val=4096),
                ParameterRule(
                    name="response_format",
                    label=I18nObject(zh_hans="回复格式", en_us="response_format"),
                    type="string",
                    help=I18nObject(
                        zh_hans="指定模型必须输出的格式",
                        en_us="specifying the format that the model must output",
                    ),
                    required=False,
                    options=["text", "json_object"],
                ),
            ],
            pricing=PriceConfig(
                input=0.0005,
                output=0.0015,
                unit=0.001,
                currency="USD",
            ),
        ),
    ),
    AzureBaseModel(
        base_model_name="gpt-35-turbo-16k",
        entity=AIModelEntity(
            model="fake-deployment-name",
            label=I18nObject(
                en_us="fake-deployment-name-label",
            ),
            model_type=ModelType.LLM,
            features=[
                ModelFeature.AGENT_THOUGHT,
                ModelFeature.MULTI_TOOL_CALL,
                ModelFeature.STREAM_TOOL_CALL,
            ],
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            model_properties={
                ModelPropertyKey.MODE: LLMMode.CHAT.value,
                ModelPropertyKey.CONTEXT_SIZE: 16385,
            },
            parameter_rules=[
                ParameterRule(
                    name="temperature",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.TEMPERATURE],
                ),
                ParameterRule(
                    name="top_p",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.TOP_P],
                ),
                ParameterRule(
                    name="presence_penalty",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.PRESENCE_PENALTY],
                ),
                ParameterRule(
                    name="frequency_penalty",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.FREQUENCY_PENALTY],
                ),
                _get_max_tokens(default=512, min_val=1, max_val=16385),
            ],
            pricing=PriceConfig(
                input=0.003,
                output=0.004,
                unit=0.001,
                currency="USD",
            ),
        ),
    ),
    AzureBaseModel(
        base_model_name="gpt-35-turbo-0125",
        entity=AIModelEntity(
            model="fake-deployment-name",
            label=I18nObject(
                en_us="fake-deployment-name-label",
            ),
            model_type=ModelType.LLM,
            features=[
                ModelFeature.AGENT_THOUGHT,
                ModelFeature.MULTI_TOOL_CALL,
                ModelFeature.STREAM_TOOL_CALL,
            ],
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            model_properties={
                ModelPropertyKey.MODE: LLMMode.CHAT.value,
                ModelPropertyKey.CONTEXT_SIZE: 16385,
            },
            parameter_rules=[
                ParameterRule(
                    name="temperature",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.TEMPERATURE],
                ),
                ParameterRule(
                    name="top_p",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.TOP_P],
                ),
                ParameterRule(
                    name="presence_penalty",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.PRESENCE_PENALTY],
                ),
                ParameterRule(
                    name="frequency_penalty",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.FREQUENCY_PENALTY],
                ),
                _get_max_tokens(default=512, min_val=1, max_val=4096),
                ParameterRule(
                    name="response_format",
                    label=I18nObject(zh_hans="回复格式", en_us="response_format"),
                    type="string",
                    help=I18nObject(
                        zh_hans="指定模型必须输出的格式",
                        en_us="specifying the format that the model must output",
                    ),
                    required=False,
                    options=["text", "json_object"],
                ),
            ],
            pricing=PriceConfig(
                input=0.0005,
                output=0.0015,
                unit=0.001,
                currency="USD",
            ),
        ),
    ),
    AzureBaseModel(
        base_model_name="gpt-4",
        entity=AIModelEntity(
            model="fake-deployment-name",
            label=I18nObject(
                en_us="fake-deployment-name-label",
            ),
            model_type=ModelType.LLM,
            features=[
                ModelFeature.AGENT_THOUGHT,
                ModelFeature.MULTI_TOOL_CALL,
                ModelFeature.STREAM_TOOL_CALL,
            ],
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            model_properties={
                ModelPropertyKey.MODE: LLMMode.CHAT.value,
                ModelPropertyKey.CONTEXT_SIZE: 8192,
            },
            parameter_rules=[
                ParameterRule(
                    name="temperature",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.TEMPERATURE],
                ),
                ParameterRule(
                    name="top_p",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.TOP_P],
                ),
                ParameterRule(
                    name="presence_penalty",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.PRESENCE_PENALTY],
                ),
                ParameterRule(
                    name="frequency_penalty",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.FREQUENCY_PENALTY],
                ),
                _get_max_tokens(default=512, min_val=1, max_val=8192),
                ParameterRule(
                    name="seed",
                    label=I18nObject(zh_hans="种子", en_us="Seed"),
                    type="int",
                    help=AZURE_DEFAULT_PARAM_SEED_HELP,
                    required=False,
                    precision=0,
                    min=0,
                    max=2147483647,
                ),
                ParameterRule(
                    name="response_format",
                    label=I18nObject(zh_hans="回复格式", en_us="response_format"),
                    type="string",
                    help=I18nObject(
                        zh_hans="指定模型必须输出的格式",
                        en_us="specifying the format that the model must output",
                    ),
                    required=False,
                    options=["text", "json_object"],
                ),
            ],
            pricing=PriceConfig(
                input=0.03,
                output=0.06,
                unit=0.001,
                currency="USD",
            ),
        ),
    ),
    AzureBaseModel(
        base_model_name="gpt-4-32k",
        entity=AIModelEntity(
            model="fake-deployment-name",
            label=I18nObject(
                en_us="fake-deployment-name-label",
            ),
            model_type=ModelType.LLM,
            features=[
                ModelFeature.AGENT_THOUGHT,
                ModelFeature.MULTI_TOOL_CALL,
                ModelFeature.STREAM_TOOL_CALL,
            ],
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            model_properties={
                ModelPropertyKey.MODE: LLMMode.CHAT.value,
                ModelPropertyKey.CONTEXT_SIZE: 32768,
            },
            parameter_rules=[
                ParameterRule(
                    name="temperature",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.TEMPERATURE],
                ),
                ParameterRule(
                    name="top_p",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.TOP_P],
                ),
                ParameterRule(
                    name="presence_penalty",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.PRESENCE_PENALTY],
                ),
                ParameterRule(
                    name="frequency_penalty",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.FREQUENCY_PENALTY],
                ),
                _get_max_tokens(default=512, min_val=1, max_val=32768),
                ParameterRule(
                    name="seed",
                    label=I18nObject(zh_hans="种子", en_us="Seed"),
                    type="int",
                    help=AZURE_DEFAULT_PARAM_SEED_HELP,
                    required=False,
                    precision=0,
                    min=0,
                    max=2147483647,
                ),
                ParameterRule(
                    name="response_format",
                    label=I18nObject(zh_hans="回复格式", en_us="response_format"),
                    type="string",
                    help=I18nObject(
                        zh_hans="指定模型必须输出的格式",
                        en_us="specifying the format that the model must output",
                    ),
                    required=False,
                    options=["text", "json_object"],
                ),
            ],
            pricing=PriceConfig(
                input=0.06,
                output=0.12,
                unit=0.001,
                currency="USD",
            ),
        ),
    ),
    AzureBaseModel(
        base_model_name="gpt-4-0125-preview",
        entity=AIModelEntity(
            model="fake-deployment-name",
            label=I18nObject(
                en_us="fake-deployment-name-label",
            ),
            model_type=ModelType.LLM,
            features=[
                ModelFeature.AGENT_THOUGHT,
                ModelFeature.MULTI_TOOL_CALL,
                ModelFeature.STREAM_TOOL_CALL,
            ],
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            model_properties={
                ModelPropertyKey.MODE: LLMMode.CHAT.value,
                ModelPropertyKey.CONTEXT_SIZE: 128000,
            },
            parameter_rules=[
                ParameterRule(
                    name="temperature",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.TEMPERATURE],
                ),
                ParameterRule(
                    name="top_p",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.TOP_P],
                ),
                ParameterRule(
                    name="presence_penalty",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.PRESENCE_PENALTY],
                ),
                ParameterRule(
                    name="frequency_penalty",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.FREQUENCY_PENALTY],
                ),
                _get_max_tokens(default=512, min_val=1, max_val=4096),
                ParameterRule(
                    name="seed",
                    label=I18nObject(zh_hans="种子", en_us="Seed"),
                    type="int",
                    help=AZURE_DEFAULT_PARAM_SEED_HELP,
                    required=False,
                    precision=0,
                    min=0,
                    max=2147483647,
                ),
                ParameterRule(
                    name="response_format",
                    label=I18nObject(zh_hans="回复格式", en_us="response_format"),
                    type="string",
                    help=I18nObject(
                        zh_hans="指定模型必须输出的格式",
                        en_us="specifying the format that the model must output",
                    ),
                    required=False,
                    options=["text", "json_object"],
                ),
            ],
            pricing=PriceConfig(
                input=0.01,
                output=0.03,
                unit=0.001,
                currency="USD",
            ),
        ),
    ),
    AzureBaseModel(
        base_model_name="gpt-4-1106-preview",
        entity=AIModelEntity(
            model="fake-deployment-name",
            label=I18nObject(
                en_us="fake-deployment-name-label",
            ),
            model_type=ModelType.LLM,
            features=[
                ModelFeature.AGENT_THOUGHT,
                ModelFeature.MULTI_TOOL_CALL,
                ModelFeature.STREAM_TOOL_CALL,
            ],
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            model_properties={
                ModelPropertyKey.MODE: LLMMode.CHAT.value,
                ModelPropertyKey.CONTEXT_SIZE: 128000,
            },
            parameter_rules=[
                ParameterRule(
                    name="temperature",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.TEMPERATURE],
                ),
                ParameterRule(
                    name="top_p",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.TOP_P],
                ),
                ParameterRule(
                    name="presence_penalty",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.PRESENCE_PENALTY],
                ),
                ParameterRule(
                    name="frequency_penalty",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.FREQUENCY_PENALTY],
                ),
                _get_max_tokens(default=512, min_val=1, max_val=4096),
                ParameterRule(
                    name="seed",
                    label=I18nObject(zh_hans="种子", en_us="Seed"),
                    type="int",
                    help=AZURE_DEFAULT_PARAM_SEED_HELP,
                    required=False,
                    precision=0,
                    min=0,
                    max=2147483647,
                ),
                ParameterRule(
                    name="response_format",
                    label=I18nObject(zh_hans="回复格式", en_us="response_format"),
                    type="string",
                    help=I18nObject(
                        zh_hans="指定模型必须输出的格式",
                        en_us="specifying the format that the model must output",
                    ),
                    required=False,
                    options=["text", "json_object"],
                ),
            ],
            pricing=PriceConfig(
                input=0.01,
                output=0.03,
                unit=0.001,
                currency="USD",
            ),
        ),
    ),
    AzureBaseModel(
        base_model_name="gpt-4o-mini",
        entity=AIModelEntity(
            model="fake-deployment-name",
            label=I18nObject(
                en_us="fake-deployment-name-label",
            ),
            model_type=ModelType.LLM,
            features=[
                ModelFeature.AGENT_THOUGHT,
                ModelFeature.VISION,
                ModelFeature.MULTI_TOOL_CALL,
                ModelFeature.STREAM_TOOL_CALL,
            ],
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            model_properties={
                ModelPropertyKey.MODE: LLMMode.CHAT.value,
                ModelPropertyKey.CONTEXT_SIZE: 128000,
            },
            parameter_rules=[
                ParameterRule(
                    name="temperature",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.TEMPERATURE],
                ),
                ParameterRule(
                    name="top_p",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.TOP_P],
                ),
                ParameterRule(
                    name="presence_penalty",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.PRESENCE_PENALTY],
                ),
                ParameterRule(
                    name="frequency_penalty",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.FREQUENCY_PENALTY],
                ),
                _get_max_tokens(default=512, min_val=1, max_val=16384),
                ParameterRule(
                    name="seed",
                    label=I18nObject(zh_hans="种子", en_us="Seed"),
                    type="int",
                    help=AZURE_DEFAULT_PARAM_SEED_HELP,
                    required=False,
                    precision=0,
                    min=0,
                    max=2147483647,
                ),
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
            ],
            pricing=PriceConfig(
                input=0.150,
                output=0.600,
                unit=0.000001,
                currency="USD",
            ),
        ),
    ),
    AzureBaseModel(
        base_model_name="gpt-4o-mini-2024-07-18",
        entity=AIModelEntity(
            model="fake-deployment-name",
            label=I18nObject(
                en_us="fake-deployment-name-label",
            ),
            model_type=ModelType.LLM,
            features=[
                ModelFeature.AGENT_THOUGHT,
                ModelFeature.VISION,
                ModelFeature.MULTI_TOOL_CALL,
                ModelFeature.STREAM_TOOL_CALL,
                ModelFeature.STRUCTURED_OUTPUT,
            ],
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            model_properties={
                ModelPropertyKey.MODE: LLMMode.CHAT.value,
                ModelPropertyKey.CONTEXT_SIZE: 128000,
            },
            parameter_rules=[
                ParameterRule(
                    name="temperature",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.TEMPERATURE],
                ),
                ParameterRule(
                    name="top_p",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.TOP_P],
                ),
                ParameterRule(
                    name="presence_penalty",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.PRESENCE_PENALTY],
                ),
                ParameterRule(
                    name="frequency_penalty",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.FREQUENCY_PENALTY],
                ),
                _get_max_tokens(default=512, min_val=1, max_val=16384),
                ParameterRule(
                    name="seed",
                    label=I18nObject(zh_hans="种子", en_us="Seed"),
                    type="int",
                    help=AZURE_DEFAULT_PARAM_SEED_HELP,
                    required=False,
                    precision=0,
                    min=0,
                    max=2147483647,
                ),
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
            ],
            pricing=PriceConfig(
                input=0.150,
                output=0.600,
                unit=0.000001,
                currency="USD",
            ),
        ),
    ),
    AzureBaseModel(
        base_model_name="gpt-4o",
        entity=AIModelEntity(
            model="fake-deployment-name",
            label=I18nObject(
                en_us="fake-deployment-name-label",
            ),
            model_type=ModelType.LLM,
            features=[
                ModelFeature.AGENT_THOUGHT,
                ModelFeature.VISION,
                ModelFeature.MULTI_TOOL_CALL,
                ModelFeature.STREAM_TOOL_CALL,
            ],
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            model_properties={
                ModelPropertyKey.MODE: LLMMode.CHAT.value,
                ModelPropertyKey.CONTEXT_SIZE: 128000,
            },
            parameter_rules=[
                ParameterRule(
                    name="temperature",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.TEMPERATURE],
                ),
                ParameterRule(
                    name="top_p",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.TOP_P],
                ),
                ParameterRule(
                    name="presence_penalty",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.PRESENCE_PENALTY],
                ),
                ParameterRule(
                    name="frequency_penalty",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.FREQUENCY_PENALTY],
                ),
                _get_max_tokens(default=512, min_val=1, max_val=16384),
                ParameterRule(
                    name="seed",
                    label=I18nObject(zh_hans="种子", en_us="Seed"),
                    type="int",
                    help=AZURE_DEFAULT_PARAM_SEED_HELP,
                    required=False,
                    precision=0,
                    min=0,
                    max=2147483647,
                ),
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
            ],
            pricing=PriceConfig(
                input=2.50,
                output=10.00,
                unit=0.000001,
                currency="USD",
            ),
        ),
    ),
    AzureBaseModel(
        base_model_name="gpt-4o-2024-05-13",
        entity=AIModelEntity(
            model="fake-deployment-name",
            label=I18nObject(
                en_us="fake-deployment-name-label",
            ),
            model_type=ModelType.LLM,
            features=[
                ModelFeature.AGENT_THOUGHT,
                ModelFeature.VISION,
                ModelFeature.MULTI_TOOL_CALL,
                ModelFeature.STREAM_TOOL_CALL,
            ],
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            model_properties={
                ModelPropertyKey.MODE: LLMMode.CHAT.value,
                ModelPropertyKey.CONTEXT_SIZE: 128000,
            },
            parameter_rules=[
                ParameterRule(
                    name="temperature",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.TEMPERATURE],
                ),
                ParameterRule(
                    name="top_p",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.TOP_P],
                ),
                ParameterRule(
                    name="presence_penalty",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.PRESENCE_PENALTY],
                ),
                ParameterRule(
                    name="frequency_penalty",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.FREQUENCY_PENALTY],
                ),
                _get_max_tokens(default=512, min_val=1, max_val=4096),
                ParameterRule(
                    name="seed",
                    label=I18nObject(zh_hans="种子", en_us="Seed"),
                    type="int",
                    help=AZURE_DEFAULT_PARAM_SEED_HELP,
                    required=False,
                    precision=0,
                    min=0,
                    max=2147483647,
                ),
                ParameterRule(
                    name="response_format",
                    label=I18nObject(zh_hans="回复格式", en_us="response_format"),
                    type="string",
                    help=I18nObject(
                        zh_hans="指定模型必须输出的格式",
                        en_us="specifying the format that the model must output",
                    ),
                    required=False,
                    options=["text", "json_object"],
                ),
            ],
            pricing=PriceConfig(
                input=5.00,
                output=15.00,
                unit=0.000001,
                currency="USD",
            ),
        ),
    ),
    AzureBaseModel(
        base_model_name="gpt-4o-2024-08-06",
        entity=AIModelEntity(
            model="fake-deployment-name",
            label=I18nObject(
                en_us="fake-deployment-name-label",
            ),
            model_type=ModelType.LLM,
            features=[
                ModelFeature.AGENT_THOUGHT,
                ModelFeature.VISION,
                ModelFeature.MULTI_TOOL_CALL,
                ModelFeature.STREAM_TOOL_CALL,
                ModelFeature.STRUCTURED_OUTPUT,
            ],
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            model_properties={
                ModelPropertyKey.MODE: LLMMode.CHAT.value,
                ModelPropertyKey.CONTEXT_SIZE: 128000,
            },
            parameter_rules=[
                ParameterRule(
                    name="temperature",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.TEMPERATURE],
                ),
                ParameterRule(
                    name="top_p",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.TOP_P],
                ),
                ParameterRule(
                    name="presence_penalty",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.PRESENCE_PENALTY],
                ),
                ParameterRule(
                    name="frequency_penalty",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.FREQUENCY_PENALTY],
                ),
                _get_max_tokens(default=512, min_val=1, max_val=16384),
                ParameterRule(
                    name="seed",
                    label=I18nObject(zh_hans="种子", en_us="Seed"),
                    type="int",
                    help=AZURE_DEFAULT_PARAM_SEED_HELP,
                    required=False,
                    precision=0,
                    min=0,
                    max=2147483647,
                ),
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
            ],
            pricing=PriceConfig(
                input=2.50,
                output=10.00,
                unit=0.000001,
                currency="USD",
            ),
        ),
    ),
    AzureBaseModel(
        base_model_name="gpt-4o-2024-11-20",
        entity=AIModelEntity(
            model="fake-deployment-name",
            label=I18nObject(
                en_us="fake-deployment-name-label",
            ),
            model_type=ModelType.LLM,
            features=[
                ModelFeature.AGENT_THOUGHT,
                ModelFeature.VISION,
                ModelFeature.MULTI_TOOL_CALL,
                ModelFeature.STREAM_TOOL_CALL,
                ModelFeature.STRUCTURED_OUTPUT,
            ],
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            model_properties={
                ModelPropertyKey.MODE: LLMMode.CHAT.value,
                ModelPropertyKey.CONTEXT_SIZE: 128000,
            },
            parameter_rules=[
                ParameterRule(
                    name="temperature",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.TEMPERATURE],
                ),
                ParameterRule(
                    name="top_p",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.TOP_P],
                ),
                ParameterRule(
                    name="presence_penalty",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.PRESENCE_PENALTY],
                ),
                ParameterRule(
                    name="frequency_penalty",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.FREQUENCY_PENALTY],
                ),
                _get_max_tokens(default=512, min_val=1, max_val=16384),
                ParameterRule(
                    name="seed",
                    label=I18nObject(zh_hans="种子", en_us="Seed"),
                    type="int",
                    help=AZURE_DEFAULT_PARAM_SEED_HELP,
                    required=False,
                    precision=0,
                    min=0,
                    max=2147483647,
                ),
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
            ],
            pricing=PriceConfig(
                input=2.50,
                output=10.00,
                unit=0.000001,
                currency="USD",
            ),
        ),
    ),
    AzureBaseModel(
        base_model_name="gpt-4.5-preview",
        entity=AIModelEntity(
            model="fake-deployment-name",
            label=I18nObject(
                en_us="fake-deployment-name-label",
            ),
            model_type=ModelType.LLM,
            features=[
                ModelFeature.AGENT_THOUGHT,
                ModelFeature.VISION,
                ModelFeature.MULTI_TOOL_CALL,
                ModelFeature.STREAM_TOOL_CALL,
                ModelFeature.STRUCTURED_OUTPUT,
            ],
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            model_properties={
                ModelPropertyKey.MODE: LLMMode.CHAT.value,
                ModelPropertyKey.CONTEXT_SIZE: 128000,
            },
            parameter_rules=[
                ParameterRule(
                    name="temperature",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.TEMPERATURE],
                ),
                ParameterRule(
                    name="top_p",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.TOP_P],
                ),
                ParameterRule(
                    name="presence_penalty",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.PRESENCE_PENALTY],
                ),
                ParameterRule(
                    name="frequency_penalty",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.FREQUENCY_PENALTY],
                ),
                _get_max_tokens(default=512, min_val=1, max_val=16384),
                ParameterRule(
                    name="seed",
                    label=I18nObject(zh_hans="种子", en_us="Seed"),
                    type="int",
                    help=AZURE_DEFAULT_PARAM_SEED_HELP,
                    required=False,
                    precision=0,
                    min=0,
                    max=2147483647,
                ),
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
            ],
            pricing=PriceConfig(
                input=75.00,
                output=150.00,
                unit=0.000001,
                currency="USD",
            ),
        ),
    ),
    AzureBaseModel(
        base_model_name="gpt-4.1",
        entity=AIModelEntity(
            model="fake-deployment-name",
            label=I18nObject(
                en_us="fake-deployment-name-label",
            ),
            model_type=ModelType.LLM,
            features=[
                ModelFeature.AGENT_THOUGHT,
                ModelFeature.VISION,
                ModelFeature.MULTI_TOOL_CALL,
                ModelFeature.STREAM_TOOL_CALL,
                ModelFeature.STRUCTURED_OUTPUT,
            ],
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            model_properties={
                ModelPropertyKey.MODE: LLMMode.CHAT.value,
                ModelPropertyKey.CONTEXT_SIZE: 1047576,
            },
            parameter_rules=[
                ParameterRule(
                    name="temperature",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.TEMPERATURE],
                ),
                ParameterRule(
                    name="top_p",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.TOP_P],
                ),
                ParameterRule(
                    name="presence_penalty",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.PRESENCE_PENALTY],
                ),
                ParameterRule(
                    name="frequency_penalty",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.FREQUENCY_PENALTY],
                ),
                _get_max_tokens(default=512, min_val=1, max_val=32768),
                ParameterRule(
                    name="seed",
                    label=I18nObject(zh_hans="种子", en_us="Seed"),
                    type="int",
                    help=AZURE_DEFAULT_PARAM_SEED_HELP,
                    required=False,
                    precision=0,
                    min=0,
                    max=2147483647,
                ),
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
            ],
            pricing=PriceConfig(
                input=2.00,
                output=8.00,
                unit=0.000001,
                currency="USD",
            ),
        ),
    ),
    AzureBaseModel(
        base_model_name="gpt-4.1-mini",
        entity=AIModelEntity(
            model="fake-deployment-name",
            label=I18nObject(
                en_us="fake-deployment-name-label",
            ),
            model_type=ModelType.LLM,
            features=[
                ModelFeature.AGENT_THOUGHT,
                ModelFeature.VISION,
                ModelFeature.MULTI_TOOL_CALL,
                ModelFeature.STREAM_TOOL_CALL,
                ModelFeature.STRUCTURED_OUTPUT,
            ],
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            model_properties={
                ModelPropertyKey.MODE: LLMMode.CHAT.value,
                ModelPropertyKey.CONTEXT_SIZE: 1047576,
            },
            parameter_rules=[
                ParameterRule(
                    name="temperature",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.TEMPERATURE],
                ),
                ParameterRule(
                    name="top_p",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.TOP_P],
                ),
                ParameterRule(
                    name="presence_penalty",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.PRESENCE_PENALTY],
                ),
                ParameterRule(
                    name="frequency_penalty",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.FREQUENCY_PENALTY],
                ),
                _get_max_tokens(default=512, min_val=1, max_val=32768),
                ParameterRule(
                    name="seed",
                    label=I18nObject(zh_hans="种子", en_us="Seed"),
                    type="int",
                    help=AZURE_DEFAULT_PARAM_SEED_HELP,
                    required=False,
                    precision=0,
                    min=0,
                    max=2147483647,
                ),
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
            ],
            pricing=PriceConfig(
                input=0.40,
                output=1.60,
                unit=0.000001,
                currency="USD",
            ),
        ),
    ),
    AzureBaseModel(
        base_model_name="gpt-4.1-nano",
        entity=AIModelEntity(
            model="fake-deployment-name",
            label=I18nObject(
                en_us="fake-deployment-name-label",
            ),
            model_type=ModelType.LLM,
            features=[
                ModelFeature.AGENT_THOUGHT,
                ModelFeature.VISION,
                ModelFeature.MULTI_TOOL_CALL,
                ModelFeature.STREAM_TOOL_CALL,
                ModelFeature.STRUCTURED_OUTPUT,
            ],
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            model_properties={
                ModelPropertyKey.MODE: LLMMode.CHAT.value,
                ModelPropertyKey.CONTEXT_SIZE: 1047576,
            },
            parameter_rules=[
                ParameterRule(
                    name="temperature",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.TEMPERATURE],
                ),
                ParameterRule(
                    name="top_p",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.TOP_P],
                ),
                ParameterRule(
                    name="presence_penalty",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.PRESENCE_PENALTY],
                ),
                ParameterRule(
                    name="frequency_penalty",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.FREQUENCY_PENALTY],
                ),
                _get_max_tokens(default=512, min_val=1, max_val=32768),
                ParameterRule(
                    name="seed",
                    label=I18nObject(zh_hans="种子", en_us="Seed"),
                    type="int",
                    help=AZURE_DEFAULT_PARAM_SEED_HELP,
                    required=False,
                    precision=0,
                    min=0,
                    max=2147483647,
                ),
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
            ],
            pricing=PriceConfig(
                input=0.10,
                output=0.40,
                unit=0.000001,
                currency="USD",
            ),
        ),
    ),
    AzureBaseModel(
        base_model_name="gpt-4-turbo",
        entity=AIModelEntity(
            model="fake-deployment-name",
            label=I18nObject(
                en_us="fake-deployment-name-label",
            ),
            model_type=ModelType.LLM,
            features=[
                ModelFeature.AGENT_THOUGHT,
                ModelFeature.VISION,
                ModelFeature.MULTI_TOOL_CALL,
                ModelFeature.STREAM_TOOL_CALL,
            ],
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            model_properties={
                ModelPropertyKey.MODE: LLMMode.CHAT.value,
                ModelPropertyKey.CONTEXT_SIZE: 128000,
            },
            parameter_rules=[
                ParameterRule(
                    name="temperature",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.TEMPERATURE],
                ),
                ParameterRule(
                    name="top_p",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.TOP_P],
                ),
                ParameterRule(
                    name="presence_penalty",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.PRESENCE_PENALTY],
                ),
                ParameterRule(
                    name="frequency_penalty",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.FREQUENCY_PENALTY],
                ),
                _get_max_tokens(default=512, min_val=1, max_val=4096),
                ParameterRule(
                    name="seed",
                    label=I18nObject(zh_hans="种子", en_us="Seed"),
                    type="int",
                    help=AZURE_DEFAULT_PARAM_SEED_HELP,
                    required=False,
                    precision=0,
                    min=0,
                    max=2147483647,
                ),
                ParameterRule(
                    name="response_format",
                    label=I18nObject(zh_hans="回复格式", en_us="response_format"),
                    type="string",
                    help=I18nObject(
                        zh_hans="指定模型必须输出的格式",
                        en_us="specifying the format that the model must output",
                    ),
                    required=False,
                    options=["text", "json_object"],
                ),
            ],
            pricing=PriceConfig(
                input=0.01,
                output=0.03,
                unit=0.001,
                currency="USD",
            ),
        ),
    ),
    AzureBaseModel(
        base_model_name="gpt-4-turbo-2024-04-09",
        entity=AIModelEntity(
            model="fake-deployment-name",
            label=I18nObject(
                en_us="fake-deployment-name-label",
            ),
            model_type=ModelType.LLM,
            features=[
                ModelFeature.AGENT_THOUGHT,
                ModelFeature.VISION,
                ModelFeature.MULTI_TOOL_CALL,
                ModelFeature.STREAM_TOOL_CALL,
            ],
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            model_properties={
                ModelPropertyKey.MODE: LLMMode.CHAT.value,
                ModelPropertyKey.CONTEXT_SIZE: 128000,
            },
            parameter_rules=[
                ParameterRule(
                    name="temperature",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.TEMPERATURE],
                ),
                ParameterRule(
                    name="top_p",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.TOP_P],
                ),
                ParameterRule(
                    name="presence_penalty",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.PRESENCE_PENALTY],
                ),
                ParameterRule(
                    name="frequency_penalty",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.FREQUENCY_PENALTY],
                ),
                _get_max_tokens(default=512, min_val=1, max_val=4096),
                ParameterRule(
                    name="seed",
                    label=I18nObject(zh_hans="种子", en_us="Seed"),
                    type="int",
                    help=AZURE_DEFAULT_PARAM_SEED_HELP,
                    required=False,
                    precision=0,
                    min=0,
                    max=2147483647,
                ),
                ParameterRule(
                    name="response_format",
                    label=I18nObject(zh_hans="回复格式", en_us="response_format"),
                    type="string",
                    help=I18nObject(
                        zh_hans="指定模型必须输出的格式",
                        en_us="specifying the format that the model must output",
                    ),
                    required=False,
                    options=["text", "json_object"],
                ),
            ],
            pricing=PriceConfig(
                input=0.01,
                output=0.03,
                unit=0.001,
                currency="USD",
            ),
        ),
    ),
    AzureBaseModel(
        base_model_name="gpt-4-vision-preview",
        entity=AIModelEntity(
            model="fake-deployment-name",
            label=I18nObject(
                en_us="fake-deployment-name-label",
            ),
            model_type=ModelType.LLM,
            features=[ModelFeature.VISION],
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            model_properties={
                ModelPropertyKey.MODE: LLMMode.CHAT.value,
                ModelPropertyKey.CONTEXT_SIZE: 128000,
            },
            parameter_rules=[
                ParameterRule(
                    name="temperature",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.TEMPERATURE],
                ),
                ParameterRule(
                    name="top_p",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.TOP_P],
                ),
                ParameterRule(
                    name="presence_penalty",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.PRESENCE_PENALTY],
                ),
                ParameterRule(
                    name="frequency_penalty",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.FREQUENCY_PENALTY],
                ),
                _get_max_tokens(default=512, min_val=1, max_val=4096),
                ParameterRule(
                    name="seed",
                    label=I18nObject(zh_hans="种子", en_us="Seed"),
                    type="int",
                    help=AZURE_DEFAULT_PARAM_SEED_HELP,
                    required=False,
                    precision=0,
                    min=0,
                    max=2147483647,
                ),
                ParameterRule(
                    name="response_format",
                    label=I18nObject(zh_hans="回复格式", en_us="response_format"),
                    type="string",
                    help=I18nObject(
                        zh_hans="指定模型必须输出的格式",
                        en_us="specifying the format that the model must output",
                    ),
                    required=False,
                    options=["text", "json_object"],
                ),
            ],
            pricing=PriceConfig(
                input=0.01,
                output=0.03,
                unit=0.001,
                currency="USD",
            ),
        ),
    ),
    AzureBaseModel(
        base_model_name="gpt-35-turbo-instruct",
        entity=AIModelEntity(
            model="fake-deployment-name",
            label=I18nObject(
                en_us="fake-deployment-name-label",
            ),
            model_type=ModelType.LLM,
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            model_properties={
                ModelPropertyKey.MODE: LLMMode.COMPLETION.value,
                ModelPropertyKey.CONTEXT_SIZE: 4096,
            },
            parameter_rules=[
                ParameterRule(
                    name="temperature",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.TEMPERATURE],
                ),
                ParameterRule(
                    name="top_p",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.TOP_P],
                ),
                ParameterRule(
                    name="presence_penalty",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.PRESENCE_PENALTY],
                ),
                ParameterRule(
                    name="frequency_penalty",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.FREQUENCY_PENALTY],
                ),
                _get_max_tokens(default=512, min_val=1, max_val=4096),
            ],
            pricing=PriceConfig(
                input=0.0015,
                output=0.002,
                unit=0.001,
                currency="USD",
            ),
        ),
    ),
    AzureBaseModel(
        base_model_name="text-davinci-003",
        entity=AIModelEntity(
            model="fake-deployment-name",
            label=I18nObject(
                en_us="fake-deployment-name-label",
            ),
            model_type=ModelType.LLM,
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            model_properties={
                ModelPropertyKey.MODE: LLMMode.COMPLETION.value,
                ModelPropertyKey.CONTEXT_SIZE: 4096,
            },
            parameter_rules=[
                ParameterRule(
                    name="temperature",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.TEMPERATURE],
                ),
                ParameterRule(
                    name="top_p",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.TOP_P],
                ),
                ParameterRule(
                    name="presence_penalty",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.PRESENCE_PENALTY],
                ),
                ParameterRule(
                    name="frequency_penalty",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.FREQUENCY_PENALTY],
                ),
                _get_max_tokens(default=512, min_val=1, max_val=4096),
            ],
            pricing=PriceConfig(
                input=0.02,
                output=0.02,
                unit=0.001,
                currency="USD",
            ),
        ),
    ),
    AzureBaseModel(
        base_model_name="o1-preview",
        entity=AIModelEntity(
            model="fake-deployment-name",
            label=I18nObject(
                en_us="fake-deployment-name-label",
            ),
            model_type=ModelType.LLM,
            features=[
                ModelFeature.AGENT_THOUGHT,
            ],
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            model_properties={
                ModelPropertyKey.MODE: LLMMode.CHAT.value,
                ModelPropertyKey.CONTEXT_SIZE: 128000,
            },
            parameter_rules=[
                _get_o1_max_tokens(default=512, min_val=1, max_val=32768),
            ],
            pricing=PriceConfig(
                input=15.00,
                output=60.00,
                unit=0.000001,
                currency="USD",
            ),
        ),
    ),
    AzureBaseModel(
        base_model_name="o1-mini",
        entity=AIModelEntity(
            model="fake-deployment-name",
            label=I18nObject(
                en_us="fake-deployment-name-label",
            ),
            model_type=ModelType.LLM,
            features=[
                ModelFeature.AGENT_THOUGHT,
            ],
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            model_properties={
                ModelPropertyKey.MODE: LLMMode.CHAT.value,
                ModelPropertyKey.CONTEXT_SIZE: 128000,
            },
            parameter_rules=[
                _get_o1_max_tokens(default=512, min_val=1, max_val=65536),
            ],
            pricing=PriceConfig(
                input=1.10,
                output=4.40,
                unit=0.000001,
                currency="USD",
            ),
        ),
    ),
    AzureBaseModel(
        base_model_name="o1",
        entity=AIModelEntity(
            model="fake-deployment-name",
            label=I18nObject(
                en_us="fake-deployment-name-label",
            ),
            model_type=ModelType.LLM,
            features=[
                ModelFeature.AGENT_THOUGHT,
                ModelFeature.VISION,
                ModelFeature.MULTI_TOOL_CALL,
                ModelFeature.STREAM_TOOL_CALL,
                ModelFeature.STRUCTURED_OUTPUT,
            ],
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            model_properties={
                ModelPropertyKey.MODE: LLMMode.CHAT.value,
                ModelPropertyKey.CONTEXT_SIZE: 200000,
            },
            parameter_rules=[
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
                        zh_hans="限制推理模型的推理工作",
                        en_us="constrains effort on reasoning for reasoning models",
                    ),
                    required=False,
                    options=["low", "medium", "high"],
                ),
                _get_o1_max_tokens(default=512, min_val=1, max_val=100000),
            ],
            pricing=PriceConfig(
                input=15.00,
                output=60.00,
                unit=0.000001,
                currency="USD",
            ),
        ),
    ),
    AzureBaseModel(
        base_model_name="o3-mini",
        entity=AIModelEntity(
            model="fake-deployment-name",
            label=I18nObject(
                en_us="fake-deployment-name-label",
            ),
            model_type=ModelType.LLM,
            features=[
                ModelFeature.AGENT_THOUGHT,
                ModelFeature.MULTI_TOOL_CALL,
                ModelFeature.STREAM_TOOL_CALL,
                ModelFeature.STRUCTURED_OUTPUT,
            ],
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            model_properties={
                ModelPropertyKey.MODE: LLMMode.CHAT.value,
                ModelPropertyKey.CONTEXT_SIZE: 200000,
            },
            parameter_rules=[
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
                        zh_hans="限制推理模型的推理工作",
                        en_us="constrains effort on reasoning for reasoning models",
                    ),
                    required=False,
                    options=["low", "medium", "high"],
                ),
                _get_o1_max_tokens(default=512, min_val=1, max_val=100000),
            ],
            pricing=PriceConfig(
                input=1.10,
                output=4.40,
                unit=0.000001,
                currency="USD",
            ),
        ),
    ),
    AzureBaseModel(
        base_model_name="o4-mini",
        entity=AIModelEntity(
            model="fake-deployment-name",
            label=I18nObject(
                en_us="fake-deployment-name-label",
            ),
            model_type=ModelType.LLM,
            features=[
                ModelFeature.AGENT_THOUGHT,
                ModelFeature.MULTI_TOOL_CALL,
                ModelFeature.STREAM_TOOL_CALL,
                ModelFeature.VISION,
                ModelFeature.STRUCTURED_OUTPUT,
            ],
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            model_properties={
                ModelPropertyKey.MODE: LLMMode.CHAT.value,
                ModelPropertyKey.CONTEXT_SIZE: 200000,
            },
            parameter_rules=[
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
                        zh_hans="限制推理模型的推理工作",
                        en_us="constrains effort on reasoning for reasoning models",
                    ),
                    required=False,
                    options=["low", "medium", "high"],
                ),
                _get_o1_max_tokens(default=512, min_val=1, max_val=100000),
            ],
            pricing=PriceConfig(
                input=1.10,
                output=4.40,
                unit=0.000001,
                currency="USD",
            ),
        ),
    ),
    AzureBaseModel(
        base_model_name="o3",
        entity=AIModelEntity(
            model="fake-deployment-name",
            label=I18nObject(
                en_us="fake-deployment-name-label",
            ),
            model_type=ModelType.LLM,
            features=[
                ModelFeature.AGENT_THOUGHT,
                ModelFeature.MULTI_TOOL_CALL,
                ModelFeature.STREAM_TOOL_CALL,
                ModelFeature.VISION,
                ModelFeature.STRUCTURED_OUTPUT,
            ],
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            model_properties={
                ModelPropertyKey.MODE: LLMMode.CHAT.value,
                ModelPropertyKey.CONTEXT_SIZE: 200000,
            },
            parameter_rules=[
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
                        zh_hans="限制推理模型的推理工作",
                        en_us="constrains effort on reasoning for reasoning models",
                    ),
                    required=False,
                    options=["low", "medium", "high"],
                ),
                _get_o1_max_tokens(default=512, min_val=1, max_val=100000),
            ],
            pricing=PriceConfig(
                input=2,
                output=8,
                unit=0.000001,
                currency="USD",
            ),
        ),
    ),
    AzureBaseModel(
        base_model_name="gpt-5",
        entity=AIModelEntity(
            model="fake-deployment-name",
            label=I18nObject(
                en_us="fake-deployment-name-label",
            ),
            model_type=ModelType.LLM,
            features=[
                ModelFeature.AGENT_THOUGHT,
                ModelFeature.MULTI_TOOL_CALL,
                ModelFeature.STREAM_TOOL_CALL,
                ModelFeature.VISION,
                ModelFeature.STRUCTURED_OUTPUT,
            ],
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            model_properties={
                ModelPropertyKey.MODE: LLMMode.CHAT.value,
                ModelPropertyKey.CONTEXT_SIZE: 272000,
            },
            parameter_rules=[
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
                        zh_hans="限制推理模型的推理工作",
                        en_us="constrains effort on reasoning for reasoning models",
                    ),
                    required=False,
                    options=["minimal", "low", "medium", "high"],
                ),
                ParameterRule(
                    name="verbosity",
                    label=I18nObject(zh_hans="详细程度", en_us="verbosity"),
                    type="string",
                    help=I18nObject(
                        zh_hans="约束模型响应的详细程度。较低的值将产生更简洁的响应，而较高的值将产生更详细的响应。"
                        "支持的值包括low、medium和high",
                        en_us="Constrains the verbosity of the model's response. "
                        "Lower values will result in more concise responses, "
                        "while higher values will result in more verbose responses. "
                        "Currently supported values are low, medium, and high",
                    ),
                    required=False,
                    options=["low", "medium", "high"],
                    default="medium",
                ),
                _get_o1_max_tokens(default=4096, min_val=1, max_val=128000),
            ],
            pricing=PriceConfig(
                input=1.25,
                output=10,
                unit=0.000001,
                currency="USD",
            ),
        ),
    ),
    AzureBaseModel(
        base_model_name="gpt-5-mini",
        entity=AIModelEntity(
            model="fake-deployment-name",
            label=I18nObject(
                en_us="fake-deployment-name-label",
            ),
            model_type=ModelType.LLM,
            features=[
                ModelFeature.AGENT_THOUGHT,
                ModelFeature.MULTI_TOOL_CALL,
                ModelFeature.STREAM_TOOL_CALL,
                ModelFeature.VISION,
                ModelFeature.STRUCTURED_OUTPUT,
            ],
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            model_properties={
                ModelPropertyKey.MODE: LLMMode.CHAT.value,
                ModelPropertyKey.CONTEXT_SIZE: 272000,
            },
            parameter_rules=[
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
                        zh_hans="限制推理模型的推理工作",
                        en_us="constrains effort on reasoning for reasoning models",
                    ),
                    required=False,
                    options=["minimal", "low", "medium", "high"],
                ),
                ParameterRule(
                    name="verbosity",
                    label=I18nObject(zh_hans="详细程度", en_us="verbosity"),
                    type="string",
                    help=I18nObject(
                        zh_hans="约束模型响应的详细程度。较低的值将产生更简洁的响应，而较高的值将产生更详细的响应。"
                        "支持的值包括low、medium和high",
                        en_us="Constrains the verbosity of the model's response. "
                        "Lower values will result in more concise responses, "
                        "while higher values will result in more verbose responses. "
                        "Currently supported values are low, medium, and high",
                    ),
                    required=False,
                    options=["low", "medium", "high"],
                    default="medium",
                ),
                _get_o1_max_tokens(default=4096, min_val=1, max_val=128000),
            ],
            pricing=PriceConfig(
                input=0.25,
                output=2,
                unit=0.000001,
                currency="USD",
            ),
        ),
    ),
    AzureBaseModel(
        base_model_name="gpt-5-nano",
        entity=AIModelEntity(
            model="fake-deployment-name",
            label=I18nObject(
                en_us="fake-deployment-name-label",
            ),
            model_type=ModelType.LLM,
            features=[
                ModelFeature.AGENT_THOUGHT,
                ModelFeature.MULTI_TOOL_CALL,
                ModelFeature.STREAM_TOOL_CALL,
                ModelFeature.VISION,
                ModelFeature.STRUCTURED_OUTPUT,
            ],
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            model_properties={
                ModelPropertyKey.MODE: LLMMode.CHAT.value,
                ModelPropertyKey.CONTEXT_SIZE: 272000,
            },
            parameter_rules=[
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
                        zh_hans="限制推理模型的推理工作",
                        en_us="constrains effort on reasoning for reasoning models",
                    ),
                    required=False,
                    options=["minimal", "low", "medium", "high"],
                ),
                ParameterRule(
                    name="verbosity",
                    label=I18nObject(zh_hans="详细程度", en_us="verbosity"),
                    type="string",
                    help=I18nObject(
                        zh_hans="约束模型响应的详细程度。较低的值将产生更简洁的响应，而较高的值将产生更详细的响应。"
                        "支持的值包括low、medium和high",
                        en_us="Constrains the verbosity of the model's response. "
                        "Lower values will result in more concise responses, "
                        "while higher values will result in more verbose responses. "
                        "Currently supported values are low, medium, and high",
                    ),
                    required=False,
                    options=["low", "medium", "high"],
                    default="medium",
                ),
                _get_o1_max_tokens(default=4096, min_val=1, max_val=128000),
            ],
            pricing=PriceConfig(
                input=0.05,
                output=0.4,
                unit=0.000001,
                currency="USD",
            ),
        ),
    ),
    AzureBaseModel(
        base_model_name="gpt-5-chat",
        entity=AIModelEntity(
            model="fake-deployment-name",
            label=I18nObject(
                en_us="fake-deployment-name-label",
            ),
            model_type=ModelType.LLM,
            features=[
                ModelFeature.AGENT_THOUGHT,
            ],
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            model_properties={
                ModelPropertyKey.MODE: LLMMode.CHAT.value,
                ModelPropertyKey.CONTEXT_SIZE: 128000,
            },
            parameter_rules=[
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
                    name="temperature",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.TEMPERATURE],
                ),
                ParameterRule(
                    name="top_p",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.TOP_P],
                ),
                _get_max_tokens(default=4096, min_val=1, max_val=16384),
            ],
            pricing=PriceConfig(
                input=1.25,
                output=10,
                unit=0.000001,
                currency="USD",
            ),
        ),
    ),
    AzureBaseModel(
        base_model_name="gpt-5-codex",
        entity=AIModelEntity(
            model="fake-deployment-name",
            label=I18nObject(
                zh_hans="gpt-5-codex",
                en_us="gpt-5-codex",
            ),
            model_type=ModelType.LLM,
            features=[
                ModelFeature.AGENT_THOUGHT,
                ModelFeature.MULTI_TOOL_CALL,
                ModelFeature.STREAM_TOOL_CALL,
                ModelFeature.STRUCTURED_OUTPUT,
            ],
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            model_properties={
                ModelPropertyKey.MODE: LLMMode.CHAT.value,
                ModelPropertyKey.CONTEXT_SIZE: 400000,
            },
            parameter_rules=[
                ParameterRule(
                    name="top_p",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.TOP_P],
                ),
                ParameterRule(
                    name="presence_penalty",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.PRESENCE_PENALTY],
                ),
                ParameterRule(
                    name="frequency_penalty",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.FREQUENCY_PENALTY],
                ),
                _get_max_tokens(default=4096, min_val=1, max_val=128000),
                ParameterRule(
                    name="seed",
                    label=I18nObject(zh_hans="种子", en_us="Seed"),
                    type="int",
                    help=AZURE_DEFAULT_PARAM_SEED_HELP,
                    required=False,
                    precision=0,
                    min=0,
                    max=2147483647,
                ),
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
                        zh_hans="限制推理模型的推理工作",
                        en_us="constrains effort on reasoning for reasoning models",
                    ),
                    required=False,
                    options=["low", "medium", "high"],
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
                    options=["auto", "detailed"],  # ["auto", "concise", "detailed"]
                ),
                ParameterRule(
                    name="verbosity",
                    label=I18nObject(zh_hans="详细程度", en_us="verbosity"),
                    type="string",
                    help=I18nObject(
                        zh_hans="限制模型响应的详细程度。",
                        en_us="Constrains the verbosity of the model's response. ",
                    ),
                    required=False,
                    options=["medium"],  # ["low", "medium", "high"]
                ),
            ],
            pricing=PriceConfig(
                input=1.25,
                output=10,
                unit=0.000001,
                currency="USD",
            ),
        ),
    ),
    AzureBaseModel(
        base_model_name="gpt-5-pro",
        entity=AIModelEntity(
            model="fake-deployment-name",
            label=I18nObject(
                en_us="fake-deployment-name-label",
            ),
            model_type=ModelType.LLM,
            features=[
                ModelFeature.AGENT_THOUGHT,
                ModelFeature.VISION,
                ModelFeature.MULTI_TOOL_CALL,
                ModelFeature.STREAM_TOOL_CALL,
                ModelFeature.STRUCTURED_OUTPUT,
            ],
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            model_properties={
                ModelPropertyKey.MODE: LLMMode.CHAT.value,
                ModelPropertyKey.CONTEXT_SIZE: 400000,
            },
            parameter_rules=[
                ParameterRule(
                    name="temperature",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.TEMPERATURE],
                ),
                ParameterRule(
                    name="top_p",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.TOP_P],
                ),
                ParameterRule(
                    name="presence_penalty",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.PRESENCE_PENALTY],
                ),
                ParameterRule(
                    name="frequency_penalty",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.FREQUENCY_PENALTY],
                ),
                _get_max_tokens(default=4096, min_val=1, max_val=128000),
                ParameterRule(
                    name="seed",
                    label=I18nObject(zh_hans="种子", en_us="Seed"),
                    type="int",
                    help=AZURE_DEFAULT_PARAM_SEED_HELP,
                    required=False,
                    precision=0,
                    min=0,
                    max=2147483647,
                ),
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
                        zh_hans="限制推理模型的推理工作",
                        en_us="constrains effort on reasoning for reasoning models",
                    ),
                    required=False,
                    options=["minimal", "low", "medium", "high"],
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
                    options=["auto", "detailed"],
                ),
                ParameterRule(
                    name="verbosity",
                    label=I18nObject(zh_hans="详细程度", en_us="verbosity"),
                    type="string",
                    help=I18nObject(
                        zh_hans="限制模型响应的详细程度。",
                        en_us="Constrains the verbosity of the model's response. ",
                    ),
                    required=False,
                    options=["low", "medium", "high"],
                ),
                _get_o1_max_tokens(default=4096, min_val=1, max_val=128000),
            ],
            pricing=PriceConfig(
                input=15,
                output=120,
                unit=0.000001,
                currency="USD",
            ),
        ),
    ),
    AzureBaseModel(
        base_model_name="grok-3",
        entity=AIModelEntity(
            model="fake-deployment-name",
            label=I18nObject(
                en_us="fake-deployment-name-label",
            ),
            model_type=ModelType.LLM,
            features=[
                ModelFeature.AGENT_THOUGHT,
                ModelFeature.MULTI_TOOL_CALL,
                ModelFeature.STREAM_TOOL_CALL,
            ],
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            model_properties={
                ModelPropertyKey.MODE: LLMMode.CHAT.value,
                ModelPropertyKey.CONTEXT_SIZE: 131072,
            },
            parameter_rules=[
                ParameterRule(
                    name="temperature",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.TEMPERATURE],
                ),
                ParameterRule(
                    name="top_p",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.TOP_P],
                ),
                ParameterRule(
                    name="frequency_penalty",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.FREQUENCY_PENALTY],
                ),
                _get_o1_max_tokens(default=512, min_val=1, max_val=32768),
                ParameterRule(
                    name="seed",
                    label=I18nObject(zh_hans="种子", en_us="Seed"),
                    type="int",
                    help=AZURE_DEFAULT_PARAM_SEED_HELP,
                    required=False,
                    precision=2,
                    min=0,
                    max=1,
                ),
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
            ],
            pricing=PriceConfig(
                input=3,
                output=15,
                unit=0.000001,
                currency="USD",
            ),
        ),
    ),
    AzureBaseModel(
        base_model_name="grok-3-mini",
        entity=AIModelEntity(
            model="fake-deployment-name",
            label=I18nObject(
                en_us="fake-deployment-name-label",
            ),
            model_type=ModelType.LLM,
            features=[
                ModelFeature.AGENT_THOUGHT,
                ModelFeature.MULTI_TOOL_CALL,
                ModelFeature.STREAM_TOOL_CALL,
            ],
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            model_properties={
                ModelPropertyKey.MODE: LLMMode.CHAT.value,
                ModelPropertyKey.CONTEXT_SIZE: 131072,
            },
            parameter_rules=[
                ParameterRule(
                    name="temperature",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.TEMPERATURE],
                ),
                ParameterRule(
                    name="top_p",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.TOP_P],
                ),
                ParameterRule(
                    name="frequency_penalty",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.FREQUENCY_PENALTY],
                ),
                _get_o1_max_tokens(default=512, min_val=1, max_val=32768),
                ParameterRule(
                    name="seed",
                    label=I18nObject(zh_hans="种子", en_us="Seed"),
                    type="int",
                    help=AZURE_DEFAULT_PARAM_SEED_HELP,
                    required=False,
                    precision=2,
                    min=0,
                    max=1,
                ),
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
                        zh_hans="限制推理模型的推理工作",
                        en_us="constrains effort on reasoning for reasoning models",
                    ),
                    required=False,
                    options=["medium", "high"],
                ),
            ],
            pricing=PriceConfig(
                input=0.3,
                output=0.5,
                unit=0.000001,
                currency="USD",
            ),
        ),
    ),
    # GPT-5.1 Series
    AzureBaseModel(
        base_model_name="gpt-5.1",
        entity=AIModelEntity(
            model="fake-deployment-name",
            label=I18nObject(
                en_us="fake-deployment-name-label",
            ),
            model_type=ModelType.LLM,
            features=[
                ModelFeature.AGENT_THOUGHT,
                ModelFeature.MULTI_TOOL_CALL,
                ModelFeature.STREAM_TOOL_CALL,
                ModelFeature.VISION,
                ModelFeature.STRUCTURED_OUTPUT,
            ],
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            model_properties={
                ModelPropertyKey.MODE: LLMMode.CHAT.value,
                ModelPropertyKey.CONTEXT_SIZE: 272000,
            },
            parameter_rules=[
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
                        zh_hans="限制推理模型的推理工作",
                        en_us="constrains effort on reasoning for reasoning models",
                    ),
                    required=False,
                    options=["none", "low", "medium", "high"],
                    default="none",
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
                    default="auto",
                ),
                ParameterRule(
                    name="verbosity",
                    label=I18nObject(zh_hans="详细程度", en_us="verbosity"),
                    type="string",
                    help=I18nObject(
                        zh_hans="约束模型响应的详细程度。较低的值将产生更简洁的响应，而较高的值将产生更详细的响应。"
                        "支持的值包括low、medium和high",
                        en_us="Constrains the verbosity of the model's response. "
                        "Lower values will result in more concise responses, "
                        "while higher values will result in more verbose responses. "
                        "Currently supported values are low, medium, and high",
                    ),
                    required=False,
                    options=["low", "medium", "high"],
                    default="medium",
                ),
                _get_o1_max_tokens(default=4096, min_val=1, max_val=128000),
            ],
            pricing=PriceConfig(
                input=1.25,
                output=10,
                unit=0.000001,
                currency="USD",
            ),
        ),
    ),
    AzureBaseModel(
        base_model_name="gpt-5.1-chat",
        entity=AIModelEntity(
            model="fake-deployment-name",
            label=I18nObject(
                en_us="fake-deployment-name-label",
            ),
            model_type=ModelType.LLM,
            features=[
                ModelFeature.AGENT_THOUGHT,
                ModelFeature.MULTI_TOOL_CALL,
                ModelFeature.STREAM_TOOL_CALL,
                ModelFeature.VISION,
                ModelFeature.STRUCTURED_OUTPUT,
            ],
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            model_properties={
                ModelPropertyKey.MODE: LLMMode.CHAT.value,
                ModelPropertyKey.CONTEXT_SIZE: 128000,
            },
            parameter_rules=[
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
                        zh_hans="限制推理模型的推理工作",
                        en_us="constrains effort on reasoning for reasoning models",
                    ),
                    required=False,
                    options=["none", "minimal", "low", "medium", "high"],
                    default="none",
                ),
                ParameterRule(
                    name="verbosity",
                    label=I18nObject(zh_hans="详细程度", en_us="verbosity"),
                    type="string",
                    help=I18nObject(
                        zh_hans="约束模型响应的详细程度。较低的值将产生更简洁的响应，而较高的值将产生更详细的响应。"
                        "支持的值包括low、medium和high",
                        en_us="Constrains the verbosity of the model's response. "
                        "Lower values will result in more concise responses, "
                        "while higher values will result in more verbose responses. "
                        "Currently supported values are low, medium, and high",
                    ),
                    required=False,
                    options=["low", "medium", "high"],
                    default="medium",
                ),
                _get_o1_max_tokens(default=4096, min_val=1, max_val=16384),
            ],
            pricing=PriceConfig(
                input=1.25,
                output=10,
                unit=0.000001,
                currency="USD",
            ),
        ),
    ),
    AzureBaseModel(
        base_model_name="gpt-5.1-codex",
        entity=AIModelEntity(
            model="fake-deployment-name",
            label=I18nObject(
                en_us="fake-deployment-name-label",
            ),
            model_type=ModelType.LLM,
            features=[
                ModelFeature.AGENT_THOUGHT,
                ModelFeature.MULTI_TOOL_CALL,
                ModelFeature.STREAM_TOOL_CALL,
                ModelFeature.VISION,
                ModelFeature.STRUCTURED_OUTPUT,
            ],
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            model_properties={
                ModelPropertyKey.MODE: LLMMode.CHAT.value,
                ModelPropertyKey.CONTEXT_SIZE: 272000,
            },
            parameter_rules=[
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
                        zh_hans="限制推理模型的推理工作",
                        en_us="constrains effort on reasoning for reasoning models",
                    ),
                    required=False,
                    options=["none", "low", "medium", "high"],
                    default="none",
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
                    options=["auto", "detailed"],
                    default="auto",
                ),
                ParameterRule(
                    name="verbosity",
                    label=I18nObject(zh_hans="详细程度", en_us="verbosity"),
                    type="string",
                    help=I18nObject(
                        zh_hans="限制模型响应的详细程度。",
                        en_us="Constrains the verbosity of the model's response. ",
                    ),
                    required=False,
                    options=["medium"],
                    default="medium",
                ),
                _get_o1_max_tokens(default=4096, min_val=1, max_val=128000),
            ],
            pricing=PriceConfig(
                input=1.25,
                output=10,
                unit=0.000001,
                currency="USD",
            ),
        ),
    ),
    AzureBaseModel(
        base_model_name="gpt-5.1-codex-mini",
        entity=AIModelEntity(
            model="fake-deployment-name",
            label=I18nObject(
                en_us="fake-deployment-name-label",
            ),
            model_type=ModelType.LLM,
            features=[
                ModelFeature.AGENT_THOUGHT,
                ModelFeature.MULTI_TOOL_CALL,
                ModelFeature.STREAM_TOOL_CALL,
                ModelFeature.VISION,
                ModelFeature.STRUCTURED_OUTPUT,
            ],
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            model_properties={
                ModelPropertyKey.MODE: LLMMode.CHAT.value,
                ModelPropertyKey.CONTEXT_SIZE: 272000,
            },
            parameter_rules=[
                ParameterRule(
                    name="seed",
                    label=I18nObject(zh_hans="种子", en_us="Seed"),
                    type="int",
                    help=AZURE_DEFAULT_PARAM_SEED_HELP,
                    required=False,
                    precision=0,
                    min=0,
                    max=2147483647,
                ),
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
                        zh_hans="限制推理模型的推理工作",
                        en_us="constrains effort on reasoning for reasoning models",
                    ),
                    required=False,
                    options=["none", "low", "medium", "high"],
                    default="none",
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
                    options=["auto", "detailed"],
                    default="auto",
                ),
                ParameterRule(
                    name="verbosity",
                    label=I18nObject(zh_hans="详细程度", en_us="verbosity"),
                    type="string",
                    help=I18nObject(
                        zh_hans="限制模型响应的详细程度。",
                        en_us="Constrains the verbosity of the model's response. ",
                    ),
                    required=False,
                    options=["medium"],
                    default="medium",
                ),
                _get_o1_max_tokens(default=4096, min_val=1, max_val=128000),
            ],
            pricing=PriceConfig(
                input=0.3,
                output=1.2,
                unit=0.000001,
                currency="USD",
            ),
        ),
    ),
    AzureBaseModel(
        base_model_name="gpt-5.1-codex-max",
        entity=AIModelEntity(
            model="fake-deployment-name",
            label=I18nObject(
                en_us="fake-deployment-name-label",
            ),
            model_type=ModelType.LLM,
            features=[
                ModelFeature.AGENT_THOUGHT,
                ModelFeature.MULTI_TOOL_CALL,
                ModelFeature.STREAM_TOOL_CALL,
                ModelFeature.VISION,
                ModelFeature.STRUCTURED_OUTPUT,
            ],
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            model_properties={
                ModelPropertyKey.MODE: LLMMode.CHAT.value,
                ModelPropertyKey.CONTEXT_SIZE: 272000,
            },
            parameter_rules=[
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
                        zh_hans="限制推理模型的推理工作",
                        en_us="constrains effort on reasoning for reasoning models",
                    ),
                    required=False,
                    options=["none", "low", "medium", "high", "xhigh"],
                    default="none",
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
                    options=["auto", "detailed"],
                    default="auto",
                ),
                ParameterRule(
                    name="verbosity",
                    label=I18nObject(zh_hans="详细程度", en_us="verbosity"),
                    type="string",
                    help=I18nObject(
                        zh_hans="限制模型响应的详细程度。",
                        en_us="Constrains the verbosity of the model's response. ",
                    ),
                    required=False,
                    options=["medium"],
                    default="medium",
                ),
                _get_o1_max_tokens(default=4096, min_val=1, max_val=128000),
            ],
            pricing=PriceConfig(
                input=0.3,
                output=1.2,
                unit=0.000001,
                currency="USD",
            ),
        ),
    ),
    # GPT-5.2 Series
    AzureBaseModel(
        base_model_name="gpt-5.2",
        entity=AIModelEntity(
            model="fake-deployment-name",
            label=I18nObject(
                en_us="fake-deployment-name-label",
            ),
            model_type=ModelType.LLM,
            features=[
                ModelFeature.AGENT_THOUGHT,
                ModelFeature.MULTI_TOOL_CALL,
                ModelFeature.STREAM_TOOL_CALL,
                ModelFeature.VISION,
                ModelFeature.STRUCTURED_OUTPUT,
            ],
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            model_properties={
                ModelPropertyKey.MODE: LLMMode.CHAT.value,
                ModelPropertyKey.CONTEXT_SIZE: 400000,
            },
            parameter_rules=[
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
                        zh_hans="限制推理模型的推理工作",
                        en_us="constrains effort on reasoning for reasoning models",
                    ),
                    required=False,
                    options=["none", "low", "medium", "high"],
                    default="none",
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
                    default="auto",
                ),
                ParameterRule(
                    name="verbosity",
                    label=I18nObject(zh_hans="详细程度", en_us="verbosity"),
                    type="string",
                    help=I18nObject(
                        zh_hans="约束模型响应的详细程度。较低的值将产生更简洁的响应，而较高的值将产生更详细的响应。"
                        "支持的值包括low、medium和high",
                        en_us="Constrains the verbosity of the model's response. "
                        "Lower values will result in more concise responses, "
                        "while higher values will result in more verbose responses. "
                        "Currently supported values are low, medium, and high",
                    ),
                    required=False,
                    options=["low", "medium", "high"],
                    default="medium",
                ),
                _get_o1_max_tokens(default=4096, min_val=1, max_val=128000),
            ],
            pricing=PriceConfig(
                input=1.75,
                output=14,
                unit=0.000001,
                currency="USD",
            ),
        ),
    ),
    AzureBaseModel(
        base_model_name="gpt-5.2-chat",
        entity=AIModelEntity(
            model="fake-deployment-name",
            label=I18nObject(
                en_us="fake-deployment-name-label",
            ),
            model_type=ModelType.LLM,
            features=[
                ModelFeature.AGENT_THOUGHT,
                ModelFeature.MULTI_TOOL_CALL,
                ModelFeature.STREAM_TOOL_CALL,
                ModelFeature.VISION,
                ModelFeature.STRUCTURED_OUTPUT,
            ],
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            model_properties={
                ModelPropertyKey.MODE: LLMMode.CHAT.value,
                ModelPropertyKey.CONTEXT_SIZE: 128000,
            },
            parameter_rules=[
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
                        zh_hans="限制推理模型的推理工作",
                        en_us="constrains effort on reasoning for reasoning models",
                    ),
                    required=False,
                    options=["none", "minimal", "low", "medium", "high"],
                    default="none",
                ),
                ParameterRule(
                    name="verbosity",
                    label=I18nObject(zh_hans="详细程度", en_us="verbosity"),
                    type="string",
                    help=I18nObject(
                        zh_hans="约束模型响应的详细程度。较低的值将产生更简洁的响应，而较高的值将产生更详细的响应。"
                        "支持的值包括low、medium和high",
                        en_us="Constrains the verbosity of the model's response. "
                        "Lower values will result in more concise responses, "
                        "while higher values will result in more verbose responses. "
                        "Currently supported values are low, medium, and high",
                    ),
                    required=False,
                    options=["low", "medium", "high"],
                    default="medium",
                ),
                _get_o1_max_tokens(default=4096, min_val=1, max_val=16384),
            ],
            pricing=PriceConfig(
                input=1.75,
                output=14,
                unit=0.000001,
                currency="USD",
            ),
        ),
    ),
    AzureBaseModel(
        base_model_name="gpt-5.2-codex",
        entity=AIModelEntity(
            model="fake-deployment-name",
            label=I18nObject(
                en_us="fake-deployment-name-label",
            ),
            model_type=ModelType.LLM,
            features=[
                ModelFeature.AGENT_THOUGHT,
                ModelFeature.MULTI_TOOL_CALL,
                ModelFeature.STREAM_TOOL_CALL,
                ModelFeature.VISION,
                ModelFeature.STRUCTURED_OUTPUT,
            ],
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            model_properties={
                ModelPropertyKey.MODE: LLMMode.CHAT.value,
                ModelPropertyKey.CONTEXT_SIZE: 400000,
            },
            parameter_rules=[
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
                        zh_hans="限制推理模型的推理工作",
                        en_us="constrains effort on reasoning for reasoning models",
                    ),
                    required=False,
                    options=["none", "low", "medium", "high"],
                    default="none",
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
                    options=["auto", "detailed"],
                    default="auto",
                ),
                ParameterRule(
                    name="verbosity",
                    label=I18nObject(zh_hans="详细程度", en_us="verbosity"),
                    type="string",
                    help=I18nObject(
                        zh_hans="限制模型响应的详细程度。",
                        en_us="Constrains the verbosity of the model's response. ",
                    ),
                    required=False,
                    options=["medium"],
                    default="medium",
                ),
                _get_o1_max_tokens(default=4096, min_val=1, max_val=128000),
            ],
            pricing=PriceConfig(
                input=1.25,
                output=10,
                unit=0.000001,
                currency="USD",
            ),
        ),
    ),
    # GPT-5.3 Series
    AzureBaseModel(
        base_model_name="gpt-5.3-chat",
        entity=AIModelEntity(
            model="fake-deployment-name",
            label=I18nObject(
                en_us="fake-deployment-name-label",
            ),
            model_type=ModelType.LLM,
            features=[
                ModelFeature.AGENT_THOUGHT,
                ModelFeature.MULTI_TOOL_CALL,
                ModelFeature.STREAM_TOOL_CALL,
                ModelFeature.VISION,
                ModelFeature.STRUCTURED_OUTPUT,
            ],
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            model_properties={
                ModelPropertyKey.MODE: LLMMode.CHAT.value,
                ModelPropertyKey.CONTEXT_SIZE: 128000,
            },
            parameter_rules=[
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
                        zh_hans="限制推理模型的推理工作",
                        en_us="constrains effort on reasoning for reasoning models",
                    ),
                    required=False,
                    options=["none", "minimal", "low", "medium", "high"],
                    default="none",
                ),
                ParameterRule(
                    name="verbosity",
                    label=I18nObject(zh_hans="详细程度", en_us="verbosity"),
                    type="string",
                    help=I18nObject(
                        zh_hans="约束模型响应的详细程度。较低的值将产生更简洁的响应，而较高的值将产生更详细的响应。"
                        "支持的值包括low、medium和high",
                        en_us="Constrains the verbosity of the model's response. "
                        "Lower values will result in more concise responses, "
                        "while higher values will result in more verbose responses. "
                        "Currently supported values are low, medium, and high",
                    ),
                    required=False,
                    options=["low", "medium", "high"],
                    default="medium",
                ),
                _get_o1_max_tokens(default=4096, min_val=1, max_val=16384),
            ],
            pricing=PriceConfig(
                input=1.75,
                output=14,
                unit=0.000001,
                currency="USD",
            ),
        ),
    ),
    AzureBaseModel(
        base_model_name="gpt-5.3-codex",
        entity=AIModelEntity(
            model="fake-deployment-name",
            label=I18nObject(
                en_us="fake-deployment-name-label",
            ),
            model_type=ModelType.LLM,
            features=[
                ModelFeature.AGENT_THOUGHT,
                ModelFeature.MULTI_TOOL_CALL,
                ModelFeature.STREAM_TOOL_CALL,
                ModelFeature.VISION,
                ModelFeature.STRUCTURED_OUTPUT,
            ],
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            model_properties={
                ModelPropertyKey.MODE: LLMMode.CHAT.value,
                ModelPropertyKey.CONTEXT_SIZE: 400000,
            },
            parameter_rules=[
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
                        zh_hans="限制推理模型的推理工作",
                        en_us="constrains effort on reasoning for reasoning models",
                    ),
                    required=False,
                    options=["none", "low", "medium", "high"],
                    default="none",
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
                    default="auto",
                ),
                ParameterRule(
                    name="verbosity",
                    label=I18nObject(zh_hans="详细程度", en_us="verbosity"),
                    type="string",
                    help=I18nObject(
                        zh_hans="约束模型响应的详细程度。较低的值将产生更简洁的响应，而较高的值将产生更详细的响应。"
                        "支持的值包括low、medium和high",
                        en_us="Constrains the verbosity of the model's response. "
                        "Lower values will result in more concise responses, "
                        "while higher values will result in more verbose responses. "
                        "Currently supported values are low, medium, and high",
                    ),
                    required=False,
                    options=["low", "medium", "high"],
                    default="medium",
                ),
                _get_o1_max_tokens(default=4096, min_val=1, max_val=128000),
            ],
            pricing=PriceConfig(
                input=1.75,
                output=14,
                unit=0.000001,
                currency="USD",
            ),
        ),
    ),
    # GPT-5.4 Series
    AzureBaseModel(
        base_model_name="gpt-5.4-pro",
        entity=AIModelEntity(
            model="fake-deployment-name",
            label=I18nObject(
                en_us="fake-deployment-name-label",
            ),
            model_type=ModelType.LLM,
            features=[
                ModelFeature.AGENT_THOUGHT,
                ModelFeature.MULTI_TOOL_CALL,
                ModelFeature.STREAM_TOOL_CALL,
                ModelFeature.VISION,
                ModelFeature.STRUCTURED_OUTPUT,
            ],
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            model_properties={
                ModelPropertyKey.MODE: LLMMode.CHAT.value,
                ModelPropertyKey.CONTEXT_SIZE: 1050000,
            },
            parameter_rules=[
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
                        zh_hans="限制推理模型的推理工作",
                        en_us="constrains effort on reasoning for reasoning models",
                    ),
                    required=False,
                    options=["none", "low", "medium", "high"],
                    default="none",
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
                    default="auto",
                ),
                ParameterRule(
                    name="verbosity",
                    label=I18nObject(zh_hans="详细程度", en_us="verbosity"),
                    type="string",
                    help=I18nObject(
                        zh_hans="约束模型响应的详细程度。较低的值将产生更简洁的响应，而较高的值将产生更详细的响应。"
                        "支持的值包括low、medium和high",
                        en_us="Constrains the verbosity of the model's response. "
                        "Lower values will result in more concise responses, "
                        "while higher values will result in more verbose responses. "
                        "Currently supported values are low, medium, and high",
                    ),
                    required=False,
                    options=["low", "medium", "high"],
                    default="medium",
                ),
                _get_o1_max_tokens(default=4096, min_val=1, max_val=128000),
            ],
            pricing=PriceConfig(
                input=30,
                output=180,
                unit=0.000001,
                currency="USD",
            ),
        ),
    ),
    AzureBaseModel(
        base_model_name="gpt-5.4",
        entity=AIModelEntity(
            model="fake-deployment-name",
            label=I18nObject(
                en_us="fake-deployment-name-label",
            ),
            model_type=ModelType.LLM,
            features=[
                ModelFeature.AGENT_THOUGHT,
                ModelFeature.MULTI_TOOL_CALL,
                ModelFeature.STREAM_TOOL_CALL,
                ModelFeature.VISION,
                ModelFeature.STRUCTURED_OUTPUT,
            ],
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            model_properties={
                ModelPropertyKey.MODE: LLMMode.CHAT.value,
                ModelPropertyKey.CONTEXT_SIZE: 1050000,
            },
            parameter_rules=[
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
                        zh_hans="限制推理模型的推理工作",
                        en_us="constrains effort on reasoning for reasoning models",
                    ),
                    required=False,
                    options=["none", "low", "medium", "high"],
                    default="none",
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
                    default="auto",
                ),
                ParameterRule(
                    name="verbosity",
                    label=I18nObject(zh_hans="详细程度", en_us="verbosity"),
                    type="string",
                    help=I18nObject(
                        zh_hans="约束模型响应的详细程度。较低的值将产生更简洁的响应，而较高的值将产生更详细的响应。"
                        "支持的值包括low、medium和high",
                        en_us="Constrains the verbosity of the model's response. "
                        "Lower values will result in more concise responses, "
                        "while higher values will result in more verbose responses. "
                        "Currently supported values are low, medium, and high",
                    ),
                    required=False,
                    options=["low", "medium", "high"],
                    default="medium",
                ),
                _get_o1_max_tokens(default=4096, min_val=1, max_val=128000),
            ],
            pricing=PriceConfig(
                input=2.5,
                output=15,
                unit=0.000001,
                currency="USD",
            ),
        ),
    ),
    AzureBaseModel(
        base_model_name="gpt-5.4-mini",
        entity=AIModelEntity(
            model="fake-deployment-name",
            label=I18nObject(
                en_us="fake-deployment-name-label",
            ),
            model_type=ModelType.LLM,
            features=[
                ModelFeature.AGENT_THOUGHT,
                ModelFeature.MULTI_TOOL_CALL,
                ModelFeature.STREAM_TOOL_CALL,
                ModelFeature.VISION,
                ModelFeature.STRUCTURED_OUTPUT,
            ],
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            model_properties={
                ModelPropertyKey.MODE: LLMMode.CHAT.value,
                ModelPropertyKey.CONTEXT_SIZE: 400000,
            },
            parameter_rules=[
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
                        zh_hans="限制推理模型的推理工作",
                        en_us="constrains effort on reasoning for reasoning models",
                    ),
                    required=False,
                    options=["none", "low", "medium", "high"],
                    default="none",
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
                    default="auto",
                ),
                ParameterRule(
                    name="verbosity",
                    label=I18nObject(zh_hans="详细程度", en_us="verbosity"),
                    type="string",
                    help=I18nObject(
                        zh_hans="约束模型响应的详细程度。较低的值将产生更简洁的响应，而较高的值将产生更详细的响应。"
                        "支持的值包括low、medium和high",
                        en_us="Constrains the verbosity of the model's response. "
                        "Lower values will result in more concise responses, "
                        "while higher values will result in more verbose responses. "
                        "Currently supported values are low, medium, and high",
                    ),
                    required=False,
                    options=["low", "medium", "high"],
                    default="medium",
                ),
                _get_o1_max_tokens(default=4096, min_val=1, max_val=128000),
            ],
            pricing=PriceConfig(
                input=0.75,
                output=4.5,
                unit=0.000001,
                currency="USD",
            ),
        ),
    ),
    AzureBaseModel(
        base_model_name="gpt-5.4-nano",
        entity=AIModelEntity(
            model="fake-deployment-name",
            label=I18nObject(
                en_us="fake-deployment-name-label",
            ),
            model_type=ModelType.LLM,
            features=[
                ModelFeature.AGENT_THOUGHT,
                ModelFeature.MULTI_TOOL_CALL,
                ModelFeature.STREAM_TOOL_CALL,
                ModelFeature.VISION,
                ModelFeature.STRUCTURED_OUTPUT,
            ],
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            model_properties={
                ModelPropertyKey.MODE: LLMMode.CHAT.value,
                ModelPropertyKey.CONTEXT_SIZE: 400000,
            },
            parameter_rules=[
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
                        zh_hans="限制推理模型的推理工作",
                        en_us="constrains effort on reasoning for reasoning models",
                    ),
                    required=False,
                    options=["none", "low", "medium", "high"],
                    default="none",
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
                    default="auto",
                ),
                ParameterRule(
                    name="verbosity",
                    label=I18nObject(zh_hans="详细程度", en_us="verbosity"),
                    type="string",
                    help=I18nObject(
                        zh_hans="约束模型响应的详细程度。较低的值将产生更简洁的响应，而较高的值将产生更详细的响应。"
                        "支持的值包括low、medium和high",
                        en_us="Constrains the verbosity of the model's response. "
                        "Lower values will result in more concise responses, "
                        "while higher values will result in more verbose responses. "
                        "Currently supported values are low, medium, and high",
                    ),
                    required=False,
                    options=["low", "medium", "high"],
                    default="medium",
                ),
                _get_o1_max_tokens(default=4096, min_val=1, max_val=128000),
            ],
            pricing=PriceConfig(
                input=0.2,
                output=1.25,
                unit=0.000001,
                currency="USD",
            ),
        ),
    ),
    # GPT-5.5 Series
    # https://learn.microsoft.com/en-us/azure/foundry/foundry-models/concepts/models-sold-directly-by-azure#gpt-55
    # https://developers.openai.com/api/docs/models/gpt-5.5
    AzureBaseModel(
        base_model_name="gpt-5.5",
        entity=AIModelEntity(
            model="fake-deployment-name",
            label=I18nObject(
                en_us="fake-deployment-name-label",
            ),
            model_type=ModelType.LLM,
            features=[
                ModelFeature.AGENT_THOUGHT,
                ModelFeature.MULTI_TOOL_CALL,
                ModelFeature.STREAM_TOOL_CALL,
                ModelFeature.VISION,
                ModelFeature.STRUCTURED_OUTPUT,
            ],
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            model_properties={
                ModelPropertyKey.MODE: LLMMode.CHAT.value,
                ModelPropertyKey.CONTEXT_SIZE: 1050000,
            },
            parameter_rules=[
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
                        zh_hans="限制推理模型的推理工作。支持 none、low、medium、high、xhigh，默认值为 medium。",
                        en_us="Constrains reasoning effort. Supported values are none, low, "
                        "medium, high, and xhigh; the default is medium.",
                    ),
                    required=False,
                    options=["none", "low", "medium", "high", "xhigh"],
                    default="medium",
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
                    default="auto",
                ),
                ParameterRule(
                    name="verbosity",
                    label=I18nObject(zh_hans="详细程度", en_us="verbosity"),
                    type="string",
                    help=I18nObject(
                        zh_hans="约束模型响应的详细程度。较低的值将产生更简洁的响应，而较高的值将产生更详细的响应。"
                        "支持的值包括low、medium和high",
                        en_us="Constrains the verbosity of the model's response. "
                        "Lower values will result in more concise responses, "
                        "while higher values will result in more verbose responses. "
                        "Currently supported values are low, medium, and high",
                    ),
                    required=False,
                    options=["low", "medium", "high"],
                    default="medium",
                ),
                _get_o1_max_tokens(default=4096, min_val=1, max_val=128000),
            ],
            pricing=PriceConfig(
                input=5,
                output=30,
                unit=0.000001,
                currency="USD",
            ),
        ),
    ),
    # GPT-5.6 Series
    # https://learn.microsoft.com/en-us/azure/foundry/foundry-models/concepts/models-sold-directly-by-azure#gpt-56
    # https://developers.openai.com/api/docs/models/gpt-5.6-sol
    AzureBaseModel(
        base_model_name="gpt-5.6-sol",
        entity=AIModelEntity(
            model="fake-deployment-name",
            label=I18nObject(
                en_us="fake-deployment-name-label",
            ),
            model_type=ModelType.LLM,
            features=[
                ModelFeature.AGENT_THOUGHT,
                ModelFeature.MULTI_TOOL_CALL,
                ModelFeature.STREAM_TOOL_CALL,
                ModelFeature.VISION,
                ModelFeature.STRUCTURED_OUTPUT,
            ],
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            model_properties={
                ModelPropertyKey.MODE: LLMMode.CHAT.value,
                ModelPropertyKey.CONTEXT_SIZE: 1050000,
            },
            parameter_rules=[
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
                    default="none",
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
                    default="auto",
                ),
                ParameterRule(
                    name="verbosity",
                    label=I18nObject(zh_hans="详细程度", en_us="verbosity"),
                    type="string",
                    help=I18nObject(
                        zh_hans="约束模型响应的详细程度。较低的值将产生更简洁的响应，而较高的值将产生更详细的响应。"
                        "支持的值包括low、medium和high",
                        en_us="Constrains the verbosity of the model's response. "
                        "Lower values will result in more concise responses, "
                        "while higher values will result in more verbose responses. "
                        "Currently supported values are low, medium, and high",
                    ),
                    required=False,
                    options=["low", "medium", "high"],
                    default="medium",
                ),
                _get_o1_max_tokens(default=4096, min_val=1, max_val=128000),
            ],
            pricing=PriceConfig(
                input=5,
                output=30,
                unit=0.000001,
                currency="USD",
            ),
        ),
    ),
    AzureBaseModel(
        base_model_name="gpt-5.6-terra",
        entity=AIModelEntity(
            model="fake-deployment-name",
            label=I18nObject(
                en_us="fake-deployment-name-label",
            ),
            model_type=ModelType.LLM,
            features=[
                ModelFeature.AGENT_THOUGHT,
                ModelFeature.MULTI_TOOL_CALL,
                ModelFeature.STREAM_TOOL_CALL,
                ModelFeature.VISION,
                ModelFeature.STRUCTURED_OUTPUT,
            ],
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            model_properties={
                ModelPropertyKey.MODE: LLMMode.CHAT.value,
                ModelPropertyKey.CONTEXT_SIZE: 1050000,
            },
            parameter_rules=[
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
                    default="none",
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
                    default="auto",
                ),
                ParameterRule(
                    name="verbosity",
                    label=I18nObject(zh_hans="详细程度", en_us="verbosity"),
                    type="string",
                    help=I18nObject(
                        zh_hans="约束模型响应的详细程度。较低的值将产生更简洁的响应，而较高的值将产生更详细的响应。"
                        "支持的值包括low、medium和high",
                        en_us="Constrains the verbosity of the model's response. "
                        "Lower values will result in more concise responses, "
                        "while higher values will result in more verbose responses. "
                        "Currently supported values are low, medium, and high",
                    ),
                    required=False,
                    options=["low", "medium", "high"],
                    default="medium",
                ),
                _get_o1_max_tokens(default=4096, min_val=1, max_val=128000),
            ],
            pricing=PriceConfig(
                input=2.5,
                output=15,
                unit=0.000001,
                currency="USD",
            ),
        ),
    ),
    AzureBaseModel(
        base_model_name="gpt-5.6-luna",
        entity=AIModelEntity(
            model="fake-deployment-name",
            label=I18nObject(
                en_us="fake-deployment-name-label",
            ),
            model_type=ModelType.LLM,
            features=[
                ModelFeature.AGENT_THOUGHT,
                ModelFeature.MULTI_TOOL_CALL,
                ModelFeature.STREAM_TOOL_CALL,
                ModelFeature.VISION,
                ModelFeature.STRUCTURED_OUTPUT,
            ],
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            model_properties={
                ModelPropertyKey.MODE: LLMMode.CHAT.value,
                ModelPropertyKey.CONTEXT_SIZE: 1050000,
            },
            parameter_rules=[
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
                    default="none",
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
                    default="auto",
                ),
                ParameterRule(
                    name="verbosity",
                    label=I18nObject(zh_hans="详细程度", en_us="verbosity"),
                    type="string",
                    help=I18nObject(
                        zh_hans="约束模型响应的详细程度。较低的值将产生更简洁的响应，而较高的值将产生更详细的响应。"
                        "支持的值包括low、medium和high",
                        en_us="Constrains the verbosity of the model's response. "
                        "Lower values will result in more concise responses, "
                        "while higher values will result in more verbose responses. "
                        "Currently supported values are low, medium, and high",
                    ),
                    required=False,
                    options=["low", "medium", "high"],
                    default="medium",
                ),
                _get_o1_max_tokens(default=4096, min_val=1, max_val=128000),
            ],
            pricing=PriceConfig(
                input=1,
                output=6,
                unit=0.000001,
                currency="USD",
            ),
        ),
    ),
    AzureBaseModel(
        base_model_name="gpt-6.2-astra",
        entity=AIModelEntity(
            model="fake-deployment-name",
            label=I18nObject(en_us="fake-deployment-name-label"),
            model_type=ModelType.LLM,
            features=[
                ModelFeature.AGENT_THOUGHT,
                ModelFeature.MULTI_TOOL_CALL,
                ModelFeature.STREAM_TOOL_CALL,
                ModelFeature.VISION,
                ModelFeature.STRUCTURED_OUTPUT,
            ],
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            model_properties={
                ModelPropertyKey.MODE: LLMMode.CHAT.value,
                ModelPropertyKey.CONTEXT_SIZE: 1050000,
            },
            parameter_rules=[
                ParameterRule(
                    name="response_format",
                    label=I18nObject(zh_hans="回复格式", en_us="response_format"),
                    type="string",
                    help=I18nObject(
                        zh_hans="指定模型必须输出的格式",
                        en_us="Specifies the format that the model must output.",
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
                        en_us="Set a response JSON schema for the model to adhere to.",
                    ),
                    required=False,
                ),
                ParameterRule(
                    name="reasoning_effort",
                    label=I18nObject(zh_hans="推理工作", en_us="reasoning_effort"),
                    type="string",
                    help=I18nObject(
                        zh_hans="限制推理模型的推理工作。支持的值取决于模型。",
                        en_us="Constrains reasoning effort. Supported values depend on the model.",
                    ),
                    required=False,
                    options=["low", "medium", "high", "xhigh", "max"],
                    default="medium",
                ),
                ParameterRule(
                    name="reasoning_summary",
                    label=I18nObject(zh_hans="推理摘要", en_us="reasoning_summary"),
                    type="string",
                    help=I18nObject(
                        zh_hans="模型执行推理的摘要。",
                        en_us="A summary of the reasoning performed by the model.",
                    ),
                    required=False,
                    options=["auto", "detailed"],
                    default="auto",
                ),
                ParameterRule(
                    name="verbosity",
                    label=I18nObject(zh_hans="详细程度", en_us="verbosity"),
                    type="string",
                    help=I18nObject(
                        zh_hans="约束模型响应的详细程度。支持 low、medium 和 high。",
                        en_us="Constrains response verbosity: low, medium, or high.",
                    ),
                    required=False,
                    options=["low", "medium", "high"],
                    default="medium",
                ),
                _get_o1_max_tokens(default=4096, min_val=1, max_val=128000),
            ],
        ),
    ),
    AzureBaseModel(
        base_model_name="gpt-6.2-sol",
        entity=AIModelEntity(
            model="fake-deployment-name",
            label=I18nObject(en_us="fake-deployment-name-label"),
            model_type=ModelType.LLM,
            features=[
                ModelFeature.AGENT_THOUGHT,
                ModelFeature.MULTI_TOOL_CALL,
                ModelFeature.STREAM_TOOL_CALL,
                ModelFeature.VISION,
                ModelFeature.STRUCTURED_OUTPUT,
            ],
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            model_properties={
                ModelPropertyKey.MODE: LLMMode.CHAT.value,
                ModelPropertyKey.CONTEXT_SIZE: 1050000,
            },
            parameter_rules=[
                ParameterRule(
                    name="response_format",
                    label=I18nObject(zh_hans="回复格式", en_us="response_format"),
                    type="string",
                    help=I18nObject(
                        zh_hans="指定模型必须输出的格式",
                        en_us="Specifies the format that the model must output.",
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
                        en_us="Set a response JSON schema for the model to adhere to.",
                    ),
                    required=False,
                ),
                ParameterRule(
                    name="reasoning_effort",
                    label=I18nObject(zh_hans="推理工作", en_us="reasoning_effort"),
                    type="string",
                    help=I18nObject(
                        zh_hans="限制推理模型的推理工作。支持的值取决于模型。",
                        en_us="Constrains reasoning effort. Supported values depend on the model.",
                    ),
                    required=False,
                    options=["low", "medium", "high", "xhigh", "max"],
                    default="medium",
                ),
                ParameterRule(
                    name="reasoning_summary",
                    label=I18nObject(zh_hans="推理摘要", en_us="reasoning_summary"),
                    type="string",
                    help=I18nObject(
                        zh_hans="模型执行推理的摘要。",
                        en_us="A summary of the reasoning performed by the model.",
                    ),
                    required=False,
                    options=["auto", "detailed"],
                    default="auto",
                ),
                ParameterRule(
                    name="verbosity",
                    label=I18nObject(zh_hans="详细程度", en_us="verbosity"),
                    type="string",
                    help=I18nObject(
                        zh_hans="约束模型响应的详细程度。支持 low、medium 和 high。",
                        en_us="Constrains response verbosity: low, medium, or high.",
                    ),
                    required=False,
                    options=["low", "medium", "high"],
                    default="medium",
                ),
                _get_o1_max_tokens(default=4096, min_val=1, max_val=128000),
            ],
        ),
    ),
    AzureBaseModel(
        base_model_name="gpt-6.1-terra",
        entity=AIModelEntity(
            model="fake-deployment-name",
            label=I18nObject(en_us="fake-deployment-name-label"),
            model_type=ModelType.LLM,
            features=[
                ModelFeature.AGENT_THOUGHT,
                ModelFeature.MULTI_TOOL_CALL,
                ModelFeature.STREAM_TOOL_CALL,
                ModelFeature.VISION,
                ModelFeature.STRUCTURED_OUTPUT,
            ],
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            model_properties={
                ModelPropertyKey.MODE: LLMMode.CHAT.value,
                ModelPropertyKey.CONTEXT_SIZE: 1050000,
            },
            parameter_rules=[
                ParameterRule(
                    name="temperature",
                    **(PARAMETER_RULE_TEMPLATE[DefaultParameterName.TEMPERATURE] | {"default": None}),
                ),
                ParameterRule(
                    name="top_p",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.TOP_P],
                ),
                ParameterRule(
                    name="response_format",
                    label=I18nObject(zh_hans="回复格式", en_us="response_format"),
                    type="string",
                    help=I18nObject(
                        zh_hans="指定模型必须输出的格式",
                        en_us="Specifies the format that the model must output.",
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
                        en_us="Set a response JSON schema for the model to adhere to.",
                    ),
                    required=False,
                ),
                ParameterRule(
                    name="reasoning_effort",
                    label=I18nObject(zh_hans="推理工作", en_us="reasoning_effort"),
                    type="string",
                    help=I18nObject(
                        zh_hans="限制推理模型的推理工作。支持的值取决于模型。",
                        en_us="Constrains reasoning effort. Supported values depend on the model.",
                    ),
                    required=False,
                    options=["none", "low", "medium", "high", "xhigh", "max"],
                    default="medium",
                ),
                ParameterRule(
                    name="reasoning_summary",
                    label=I18nObject(zh_hans="推理摘要", en_us="reasoning_summary"),
                    type="string",
                    help=I18nObject(
                        zh_hans="模型执行推理的摘要。",
                        en_us="A summary of the reasoning performed by the model.",
                    ),
                    required=False,
                    options=["auto", "detailed"],
                    default="auto",
                ),
                ParameterRule(
                    name="verbosity",
                    label=I18nObject(zh_hans="详细程度", en_us="verbosity"),
                    type="string",
                    help=I18nObject(
                        zh_hans="约束模型响应的详细程度。支持 low、medium 和 high。",
                        en_us="Constrains response verbosity: low, medium, or high.",
                    ),
                    required=False,
                    options=["low", "medium", "high"],
                    default="medium",
                ),
                _get_o1_max_tokens(default=4096, min_val=1, max_val=128000),
            ],
        ),
    ),
    AzureBaseModel(
        base_model_name="gpt-6.1-sol",
        entity=AIModelEntity(
            model="fake-deployment-name",
            label=I18nObject(en_us="fake-deployment-name-label"),
            model_type=ModelType.LLM,
            features=[
                ModelFeature.AGENT_THOUGHT,
                ModelFeature.MULTI_TOOL_CALL,
                ModelFeature.STREAM_TOOL_CALL,
                ModelFeature.VISION,
                ModelFeature.STRUCTURED_OUTPUT,
            ],
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            model_properties={
                ModelPropertyKey.MODE: LLMMode.CHAT.value,
                ModelPropertyKey.CONTEXT_SIZE: 1050000,
            },
            parameter_rules=[
                ParameterRule(
                    name="response_format",
                    label=I18nObject(zh_hans="回复格式", en_us="response_format"),
                    type="string",
                    help=I18nObject(
                        zh_hans="指定模型必须输出的格式",
                        en_us="Specifies the format that the model must output.",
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
                        en_us="Set a response JSON schema for the model to adhere to.",
                    ),
                    required=False,
                ),
                ParameterRule(
                    name="reasoning_effort",
                    label=I18nObject(zh_hans="推理工作", en_us="reasoning_effort"),
                    type="string",
                    help=I18nObject(
                        zh_hans="限制推理模型的推理工作。支持的值取决于模型。",
                        en_us="Constrains reasoning effort. Supported values depend on the model.",
                    ),
                    required=False,
                    options=["low", "medium", "high", "xhigh", "max"],
                    default="medium",
                ),
                ParameterRule(
                    name="reasoning_summary",
                    label=I18nObject(zh_hans="推理摘要", en_us="reasoning_summary"),
                    type="string",
                    help=I18nObject(
                        zh_hans="模型执行推理的摘要。",
                        en_us="A summary of the reasoning performed by the model.",
                    ),
                    required=False,
                    options=["auto", "detailed"],
                    default="auto",
                ),
                ParameterRule(
                    name="verbosity",
                    label=I18nObject(zh_hans="详细程度", en_us="verbosity"),
                    type="string",
                    help=I18nObject(
                        zh_hans="约束模型响应的详细程度。支持 low、medium 和 high。",
                        en_us="Constrains response verbosity: low, medium, or high.",
                    ),
                    required=False,
                    options=["low", "medium", "high"],
                    default="medium",
                ),
                _get_o1_max_tokens(default=4096, min_val=1, max_val=128000),
            ],
            pricing=PriceConfig(
                input=2,
                output=10,
                unit=0.000001,
                currency="USD",
            ),
        ),
    ),
    AzureBaseModel(
        base_model_name="gpt-6-astra",
        entity=AIModelEntity(
            model="fake-deployment-name",
            label=I18nObject(en_us="fake-deployment-name-label"),
            model_type=ModelType.LLM,
            features=[
                ModelFeature.AGENT_THOUGHT,
                ModelFeature.MULTI_TOOL_CALL,
                ModelFeature.STREAM_TOOL_CALL,
                ModelFeature.VISION,
                ModelFeature.STRUCTURED_OUTPUT,
            ],
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            model_properties={
                ModelPropertyKey.MODE: LLMMode.CHAT.value,
                ModelPropertyKey.CONTEXT_SIZE: 1050000,
            },
            parameter_rules=[
                ParameterRule(
                    name="response_format",
                    label=I18nObject(zh_hans="回复格式", en_us="response_format"),
                    type="string",
                    help=I18nObject(
                        zh_hans="指定模型必须输出的格式",
                        en_us="Specifies the format that the model must output.",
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
                        en_us="Set a response JSON schema for the model to adhere to.",
                    ),
                    required=False,
                ),
                ParameterRule(
                    name="reasoning_effort",
                    label=I18nObject(zh_hans="推理工作", en_us="reasoning_effort"),
                    type="string",
                    help=I18nObject(
                        zh_hans="限制推理模型的推理工作。支持的值取决于模型。",
                        en_us="Constrains reasoning effort. Supported values depend on the model.",
                    ),
                    required=False,
                    options=["low", "medium", "high", "xhigh", "max"],
                    default="medium",
                ),
                ParameterRule(
                    name="reasoning_summary",
                    label=I18nObject(zh_hans="推理摘要", en_us="reasoning_summary"),
                    type="string",
                    help=I18nObject(
                        zh_hans="模型执行推理的摘要。",
                        en_us="A summary of the reasoning performed by the model.",
                    ),
                    required=False,
                    options=["auto", "detailed"],
                    default="auto",
                ),
                ParameterRule(
                    name="verbosity",
                    label=I18nObject(zh_hans="详细程度", en_us="verbosity"),
                    type="string",
                    help=I18nObject(
                        zh_hans="约束模型响应的详细程度。支持 low、medium 和 high。",
                        en_us="Constrains response verbosity: low, medium, or high.",
                    ),
                    required=False,
                    options=["low", "medium", "high"],
                    default="medium",
                ),
                _get_o1_max_tokens(default=4096, min_val=1, max_val=128000),
            ],
            pricing=PriceConfig(
                input=10,
                output=50,
                unit=0.000001,
                currency="USD",
            ),
        ),
    ),
    AzureBaseModel(
        base_model_name="gpt-6-sol",
        entity=AIModelEntity(
            model="fake-deployment-name",
            label=I18nObject(en_us="fake-deployment-name-label"),
            model_type=ModelType.LLM,
            features=[
                ModelFeature.AGENT_THOUGHT,
                ModelFeature.MULTI_TOOL_CALL,
                ModelFeature.STREAM_TOOL_CALL,
                ModelFeature.VISION,
                ModelFeature.STRUCTURED_OUTPUT,
            ],
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            model_properties={
                ModelPropertyKey.MODE: LLMMode.CHAT.value,
                ModelPropertyKey.CONTEXT_SIZE: 1050000,
            },
            parameter_rules=[
                ParameterRule(
                    name="temperature",
                    **(PARAMETER_RULE_TEMPLATE[DefaultParameterName.TEMPERATURE] | {"default": None}),
                ),
                ParameterRule(
                    name="top_p",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.TOP_P],
                ),
                ParameterRule(
                    name="response_format",
                    label=I18nObject(zh_hans="回复格式", en_us="response_format"),
                    type="string",
                    help=I18nObject(
                        zh_hans="指定模型必须输出的格式",
                        en_us="Specifies the format that the model must output.",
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
                        en_us="Set a response JSON schema for the model to adhere to.",
                    ),
                    required=False,
                ),
                ParameterRule(
                    name="reasoning_effort",
                    label=I18nObject(zh_hans="推理工作", en_us="reasoning_effort"),
                    type="string",
                    help=I18nObject(
                        zh_hans="限制推理模型的推理工作。支持的值取决于模型。",
                        en_us="Constrains reasoning effort. Supported values depend on the model.",
                    ),
                    required=False,
                    options=["none", "low", "medium", "high", "xhigh", "max"],
                    default="medium",
                ),
                ParameterRule(
                    name="reasoning_summary",
                    label=I18nObject(zh_hans="推理摘要", en_us="reasoning_summary"),
                    type="string",
                    help=I18nObject(
                        zh_hans="模型执行推理的摘要。",
                        en_us="A summary of the reasoning performed by the model.",
                    ),
                    required=False,
                    options=["auto", "detailed"],
                    default="auto",
                ),
                ParameterRule(
                    name="verbosity",
                    label=I18nObject(zh_hans="详细程度", en_us="verbosity"),
                    type="string",
                    help=I18nObject(
                        zh_hans="约束模型响应的详细程度。支持 low、medium 和 high。",
                        en_us="Constrains response verbosity: low, medium, or high.",
                    ),
                    required=False,
                    options=["low", "medium", "high"],
                    default="medium",
                ),
                _get_o1_max_tokens(default=4096, min_val=1, max_val=128000),
            ],
            pricing=PriceConfig(
                input=2,
                output=10,
                unit=0.000001,
                currency="USD",
            ),
        ),
    ),
    AzureBaseModel(
        base_model_name="gpt-6-luna",
        entity=AIModelEntity(
            model="fake-deployment-name",
            label=I18nObject(en_us="fake-deployment-name-label"),
            model_type=ModelType.LLM,
            features=[
                ModelFeature.AGENT_THOUGHT,
                ModelFeature.MULTI_TOOL_CALL,
                ModelFeature.STREAM_TOOL_CALL,
                ModelFeature.VISION,
                ModelFeature.STRUCTURED_OUTPUT,
            ],
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            model_properties={
                ModelPropertyKey.MODE: LLMMode.CHAT.value,
                ModelPropertyKey.CONTEXT_SIZE: 1050000,
            },
            parameter_rules=[
                ParameterRule(
                    name="temperature",
                    **(PARAMETER_RULE_TEMPLATE[DefaultParameterName.TEMPERATURE] | {"default": None}),
                ),
                ParameterRule(
                    name="top_p",
                    **PARAMETER_RULE_TEMPLATE[DefaultParameterName.TOP_P],
                ),
                ParameterRule(
                    name="response_format",
                    label=I18nObject(zh_hans="回复格式", en_us="response_format"),
                    type="string",
                    help=I18nObject(
                        zh_hans="指定模型必须输出的格式",
                        en_us="Specifies the format that the model must output.",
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
                        en_us="Set a response JSON schema for the model to adhere to.",
                    ),
                    required=False,
                ),
                ParameterRule(
                    name="reasoning_effort",
                    label=I18nObject(zh_hans="推理工作", en_us="reasoning_effort"),
                    type="string",
                    help=I18nObject(
                        zh_hans="限制推理模型的推理工作。支持的值取决于模型。",
                        en_us="Constrains reasoning effort. Supported values depend on the model.",
                    ),
                    required=False,
                    options=["none", "low", "medium", "high", "xhigh", "max"],
                    default="medium",
                ),
                ParameterRule(
                    name="reasoning_summary",
                    label=I18nObject(zh_hans="推理摘要", en_us="reasoning_summary"),
                    type="string",
                    help=I18nObject(
                        zh_hans="模型执行推理的摘要。",
                        en_us="A summary of the reasoning performed by the model.",
                    ),
                    required=False,
                    options=["auto", "detailed"],
                    default="auto",
                ),
                ParameterRule(
                    name="verbosity",
                    label=I18nObject(zh_hans="详细程度", en_us="verbosity"),
                    type="string",
                    help=I18nObject(
                        zh_hans="约束模型响应的详细程度。支持 low、medium 和 high。",
                        en_us="Constrains response verbosity: low, medium, or high.",
                    ),
                    required=False,
                    options=["low", "medium", "high"],
                    default="medium",
                ),
                _get_o1_max_tokens(default=4096, min_val=1, max_val=128000),
            ],
            pricing=PriceConfig(
                input=0.1,
                output=0.5,
                unit=0.000001,
                currency="USD",
            ),
        ),
    ),
]


def _apply_web_search_rules_to_responses_models() -> None:
    for base_model in LLM_BASE_MODELS:
        if not uses_responses_api(base_model.base_model_name):
            continue

        if base_model.entity.parameter_rules is None:
            base_model.entity.parameter_rules = []
        parameter_rules = base_model.entity.parameter_rules
        existing_rule_names = {rule.name for rule in parameter_rules}
        for rule in _web_search_parameter_rules():
            if rule.name not in existing_rule_names:
                parameter_rules.append(rule)


_apply_web_search_rules_to_responses_models()


EMBEDDING_BASE_MODELS = [
    AzureBaseModel(
        base_model_name="text-embedding-ada-002",
        entity=AIModelEntity(
            model="fake-deployment-name",
            label=I18nObject(en_us="fake-deployment-name-label"),
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            model_type=ModelType.TEXT_EMBEDDING,
            model_properties={
                ModelPropertyKey.CONTEXT_SIZE: 8097,
                ModelPropertyKey.MAX_CHUNKS: 32,
            },
            pricing=PriceConfig(
                input=0.0001,
                unit=0.001,
                currency="USD",
            ),
        ),
    ),
    AzureBaseModel(
        base_model_name="text-embedding-3-small",
        entity=AIModelEntity(
            model="fake-deployment-name",
            label=I18nObject(en_us="fake-deployment-name-label"),
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            model_type=ModelType.TEXT_EMBEDDING,
            model_properties={
                ModelPropertyKey.CONTEXT_SIZE: 8191,
                ModelPropertyKey.MAX_CHUNKS: 32,
            },
            pricing=PriceConfig(
                input=0.00002,
                unit=0.001,
                currency="USD",
            ),
        ),
    ),
    AzureBaseModel(
        base_model_name="text-embedding-3-large",
        entity=AIModelEntity(
            model="fake-deployment-name",
            label=I18nObject(en_us="fake-deployment-name-label"),
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            model_type=ModelType.TEXT_EMBEDDING,
            model_properties={
                ModelPropertyKey.CONTEXT_SIZE: 8191,
                ModelPropertyKey.MAX_CHUNKS: 32,
            },
            pricing=PriceConfig(
                input=0.00013,
                unit=0.001,
                currency="USD",
            ),
        ),
    ),
]
SPEECH2TEXT_BASE_MODELS = [
    AzureBaseModel(
        base_model_name="whisper-1",
        entity=AIModelEntity(
            model="fake-deployment-name",
            label=I18nObject(en_us="fake-deployment-name-label"),
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            model_type=ModelType.SPEECH2TEXT,
            model_properties={
                ModelPropertyKey.FILE_UPLOAD_LIMIT: 25,
                ModelPropertyKey.SUPPORTED_FILE_EXTENSIONS: "flac,mp3,mp4,mpeg,mpga,m4a,ogg,wav,webm",
            },
        ),
    ),
    AzureBaseModel(
        base_model_name="gpt-4o-transcribe",
        entity=AIModelEntity(
            model="fake-deployment-name",
            label=I18nObject(en_us="fake-deployment-name-label"),
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            model_type=ModelType.SPEECH2TEXT,
            model_properties={
                ModelPropertyKey.FILE_UPLOAD_LIMIT: 25,
                ModelPropertyKey.SUPPORTED_FILE_EXTENSIONS: "flac,mp3,mp4,mpeg,mpga,m4a,ogg,wav,webm",
            },
        ),
    ),
    AzureBaseModel(
        base_model_name="gpt-4o-mini-transcribe",
        entity=AIModelEntity(
            model="fake-deployment-name",
            label=I18nObject(en_us="fake-deployment-name-label"),
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            model_type=ModelType.SPEECH2TEXT,
            model_properties={
                ModelPropertyKey.FILE_UPLOAD_LIMIT: 25,
                ModelPropertyKey.SUPPORTED_FILE_EXTENSIONS: "flac,mp3,mp4,mpeg,mpga,m4a,ogg,wav,webm",
            },
        ),
    ),
    AzureBaseModel(
        base_model_name="gpt-4o-transcribe-diarize",
        entity=AIModelEntity(
            model="fake-deployment-name",
            label=I18nObject(en_us="fake-deployment-name-label"),
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            model_type=ModelType.SPEECH2TEXT,
            model_properties={
                ModelPropertyKey.FILE_UPLOAD_LIMIT: 25,
                ModelPropertyKey.SUPPORTED_FILE_EXTENSIONS: "flac,mp3,mp4,mpeg,mpga,m4a,ogg,wav,webm",
            },
        ),
        extra_invoke_params={"chunking_strategy": "auto"},
    ),
    AzureBaseModel(
        base_model_name="gpt-transcribe",
        entity=AIModelEntity(
            model="fake-deployment-name",
            label=I18nObject(en_us="fake-deployment-name-label"),
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            model_type=ModelType.SPEECH2TEXT,
            model_properties={
                ModelPropertyKey.FILE_UPLOAD_LIMIT: 25,
                ModelPropertyKey.SUPPORTED_FILE_EXTENSIONS: "flac,mp3,mp4,mpeg,mpga,m4a,ogg,wav,webm",
            },
        ),
    ),
]
TTS_BASE_MODELS = [
    AzureBaseModel(
        base_model_name="tts-1",
        entity=AIModelEntity(
            model="fake-deployment-name",
            label=I18nObject(en_us="fake-deployment-name-label"),
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            model_type=ModelType.TTS,
            model_properties={
                ModelPropertyKey.DEFAULT_VOICE: "alloy",
                ModelPropertyKey.VOICES: [
                    {
                        "mode": "alloy",
                        "name": "Alloy",
                        "language": [
                            "zh-Hans",
                            "en-US",
                            "de-DE",
                            "fr-FR",
                            "es-ES",
                            "it-IT",
                            "th-TH",
                            "id-ID",
                            "ja-JP",
                        ],
                    },
                    {
                        "mode": "echo",
                        "name": "Echo",
                        "language": [
                            "zh-Hans",
                            "en-US",
                            "de-DE",
                            "fr-FR",
                            "es-ES",
                            "it-IT",
                            "th-TH",
                            "id-ID",
                            "ja-JP",
                        ],
                    },
                    {
                        "mode": "fable",
                        "name": "Fable",
                        "language": [
                            "zh-Hans",
                            "en-US",
                            "de-DE",
                            "fr-FR",
                            "es-ES",
                            "it-IT",
                            "th-TH",
                            "id-ID",
                            "ja-JP",
                        ],
                    },
                    {
                        "mode": "onyx",
                        "name": "Onyx",
                        "language": [
                            "zh-Hans",
                            "en-US",
                            "de-DE",
                            "fr-FR",
                            "es-ES",
                            "it-IT",
                            "th-TH",
                            "id-ID",
                            "ja-JP",
                        ],
                    },
                    {
                        "mode": "nova",
                        "name": "Nova",
                        "language": [
                            "zh-Hans",
                            "en-US",
                            "de-DE",
                            "fr-FR",
                            "es-ES",
                            "it-IT",
                            "th-TH",
                            "id-ID",
                            "ja-JP",
                        ],
                    },
                    {
                        "mode": "shimmer",
                        "name": "Shimmer",
                        "language": [
                            "zh-Hans",
                            "en-US",
                            "de-DE",
                            "fr-FR",
                            "es-ES",
                            "it-IT",
                            "th-TH",
                            "id-ID",
                            "ja-JP",
                        ],
                    },
                ],
                ModelPropertyKey.WORD_LIMIT: 120,
                ModelPropertyKey.AUDIO_TYPE: "mp3",
                ModelPropertyKey.MAX_WORKERS: 5,
            },
            pricing=PriceConfig(
                input=0.015,
                unit=0.001,
                currency="USD",
            ),
        ),
    ),
    AzureBaseModel(
        base_model_name="tts-1-hd",
        entity=AIModelEntity(
            model="fake-deployment-name",
            label=I18nObject(en_us="fake-deployment-name-label"),
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            model_type=ModelType.TTS,
            model_properties={
                ModelPropertyKey.DEFAULT_VOICE: "alloy",
                ModelPropertyKey.VOICES: [
                    {
                        "mode": "alloy",
                        "name": "Alloy",
                        "language": [
                            "zh-Hans",
                            "en-US",
                            "de-DE",
                            "fr-FR",
                            "es-ES",
                            "it-IT",
                            "th-TH",
                            "id-ID",
                            "ja-JP",
                        ],
                    },
                    {
                        "mode": "echo",
                        "name": "Echo",
                        "language": [
                            "zh-Hans",
                            "en-US",
                            "de-DE",
                            "fr-FR",
                            "es-ES",
                            "it-IT",
                            "th-TH",
                            "id-ID",
                            "ja-JP",
                        ],
                    },
                    {
                        "mode": "fable",
                        "name": "Fable",
                        "language": [
                            "zh-Hans",
                            "en-US",
                            "de-DE",
                            "fr-FR",
                            "es-ES",
                            "it-IT",
                            "th-TH",
                            "id-ID",
                            "ja-JP",
                        ],
                    },
                    {
                        "mode": "onyx",
                        "name": "Onyx",
                        "language": [
                            "zh-Hans",
                            "en-US",
                            "de-DE",
                            "fr-FR",
                            "es-ES",
                            "it-IT",
                            "th-TH",
                            "id-ID",
                            "ja-JP",
                        ],
                    },
                    {
                        "mode": "nova",
                        "name": "Nova",
                        "language": [
                            "zh-Hans",
                            "en-US",
                            "de-DE",
                            "fr-FR",
                            "es-ES",
                            "it-IT",
                            "th-TH",
                            "id-ID",
                            "ja-JP",
                        ],
                    },
                    {
                        "mode": "shimmer",
                        "name": "Shimmer",
                        "language": [
                            "zh-Hans",
                            "en-US",
                            "de-DE",
                            "fr-FR",
                            "es-ES",
                            "it-IT",
                            "th-TH",
                            "id-ID",
                            "ja-JP",
                        ],
                    },
                ],
                ModelPropertyKey.WORD_LIMIT: 120,
                ModelPropertyKey.AUDIO_TYPE: "mp3",
                ModelPropertyKey.MAX_WORKERS: 5,
            },
            pricing=PriceConfig(
                input=0.03,
                unit=0.001,
                currency="USD",
            ),
        ),
    ),
    AzureBaseModel(
        base_model_name="gpt-4o-mini-tts",
        entity=AIModelEntity(
            model="fake-deployment-name",
            label=I18nObject(en_us="fake-deployment-name-label"),
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            model_type=ModelType.TTS,
            model_properties={
                ModelPropertyKey.DEFAULT_VOICE: "alloy",
                ModelPropertyKey.VOICES: [
                    {
                        "mode": "alloy",
                        "name": "Alloy",
                        "language": [
                            "zh-Hans",
                            "en-US",
                            "de-DE",
                            "fr-FR",
                            "es-ES",
                            "it-IT",
                            "th-TH",
                            "id-ID",
                            "ja-JP",
                        ],
                    },
                    {
                        "mode": "ash",
                        "name": "Ash",
                        "language": [
                            "zh-Hans",
                            "en-US",
                            "de-DE",
                            "fr-FR",
                            "es-ES",
                            "it-IT",
                            "th-TH",
                            "id-ID",
                            "ja-JP",
                        ],
                    },
                    {
                        "mode": "ballad",
                        "name": "Ballad",
                        "language": [
                            "zh-Hans",
                            "en-US",
                            "de-DE",
                            "fr-FR",
                            "es-ES",
                            "it-IT",
                            "th-TH",
                            "id-ID",
                            "ja-JP",
                        ],
                    },
                    {
                        "mode": "coral",
                        "name": "Coral",
                        "language": [
                            "zh-Hans",
                            "en-US",
                            "de-DE",
                            "fr-FR",
                            "es-ES",
                            "it-IT",
                            "th-TH",
                            "id-ID",
                            "ja-JP",
                        ],
                    },
                    {
                        "mode": "echo",
                        "name": "Echo",
                        "language": [
                            "zh-Hans",
                            "en-US",
                            "de-DE",
                            "fr-FR",
                            "es-ES",
                            "it-IT",
                            "th-TH",
                            "id-ID",
                            "ja-JP",
                        ],
                    },
                    {
                        "mode": "fable",
                        "name": "Fable",
                        "language": [
                            "zh-Hans",
                            "en-US",
                            "de-DE",
                            "fr-FR",
                            "es-ES",
                            "it-IT",
                            "th-TH",
                            "id-ID",
                            "ja-JP",
                        ],
                    },
                    {
                        "mode": "nova",
                        "name": "Nova",
                        "language": [
                            "zh-Hans",
                            "en-US",
                            "de-DE",
                            "fr-FR",
                            "es-ES",
                            "it-IT",
                            "th-TH",
                            "id-ID",
                            "ja-JP",
                        ],
                    },
                    {
                        "mode": "onyx",
                        "name": "Onyx",
                        "language": [
                            "zh-Hans",
                            "en-US",
                            "de-DE",
                            "fr-FR",
                            "es-ES",
                            "it-IT",
                            "th-TH",
                            "id-ID",
                            "ja-JP",
                        ],
                    },
                    {
                        "mode": "sage",
                        "name": "Sage",
                        "language": [
                            "zh-Hans",
                            "en-US",
                            "de-DE",
                            "fr-FR",
                            "es-ES",
                            "it-IT",
                            "th-TH",
                            "id-ID",
                            "ja-JP",
                        ],
                    },
                    {
                        "mode": "shimmer",
                        "name": "Shimmer",
                        "language": [
                            "zh-Hans",
                            "en-US",
                            "de-DE",
                            "fr-FR",
                            "es-ES",
                            "it-IT",
                            "th-TH",
                            "id-ID",
                            "ja-JP",
                        ],
                    },
                    {
                        "mode": "verse",
                        "name": "Verse",
                        "language": [
                            "zh-Hans",
                            "en-US",
                            "de-DE",
                            "fr-FR",
                            "es-ES",
                            "it-IT",
                            "th-TH",
                            "id-ID",
                            "ja-JP",
                        ],
                    },
                ],
                ModelPropertyKey.WORD_LIMIT: 120,
                ModelPropertyKey.AUDIO_TYPE: "mp3",
                ModelPropertyKey.MAX_WORKERS: 5,
            },
            pricing=PriceConfig(
                input=0.0006,
                output=0.012,
                unit=0.001,
                currency="USD",
            ),
        ),
    ),
]
