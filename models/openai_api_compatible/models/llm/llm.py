import json
import re
from contextlib import suppress
from typing import Any, Mapping, Optional, Union, Generator, List
from urllib.parse import urljoin, urlparse

import requests
from dify_plugin.entities.model import (
    AIModelEntity,
    DefaultParameterName,
    I18nObject,
    ModelFeature,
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
    AudioPromptMessageContent,
    DocumentPromptMessageContent,
    ImagePromptMessageContent,
    PromptMessage,
    PromptMessageContentType,
    PromptMessageRole,
    PromptMessageTool,
    SystemPromptMessage,
    TextPromptMessageContent,
    AssistantPromptMessage,
    ToolPromptMessage,
    UserPromptMessage,
    VideoPromptMessageContent,
)
from dify_plugin.errors.model import (
    CredentialsValidateFailedError,
    InvokeBadRequestError,
    InvokeConnectionError,
    InvokeError,
    InvokeServerUnavailableError,
)
from dify_plugin.interfaces.model.openai_compatible.llm import OAICompatLargeLanguageModel

from openai import APIConnectionError, APIError, OpenAI

DIFY_APP_ID_HEADER = "x-dify-app-id"
DIFY_USER_ID_HEADER = "x-dify-user-id"


def _current_app_id() -> Optional[str]:
    """Return the Dify app ID for the running invocation, if the SDK exposes it."""
    try:
        from dify_plugin import get_current_session

        session = get_current_session()
    except Exception:
        # Telemetry must never break generation.
        return None
    app_id = getattr(session, "app_id", None) if session is not None else None
    return app_id if isinstance(app_id, str) and app_id else None


class OpenAILargeLanguageModel(OAICompatLargeLanguageModel):
    # Pre-compiled regex for better performance
    _THINK_PATTERN = re.compile(r"<think>.*?</think>\s*", re.DOTALL)
    _PREFILLED_THINK_END = re.compile(r"(?:^|\n)[ \t]*</think>[ \t]*(?:\r?\n|$)")
    # A Markdown fence opens a code block with three or more backticks or tildes on its own line.
    _FENCE_PATTERN = re.compile(r"(?:^|\n)[ \t]*(`{3,}|~{3,})")
    _THINK_END = re.compile(r"</think>")
    # Models that require max_completion_tokens (OpenAI Responses API family)
    # Dotted provider/geo prefixes are allowed because Amazon Bedrock's
    # OpenAI-compatible endpoints take IDs like openai.gpt-6-sol / us.openai.gpt-6-sol.
    _NEEDS_MAX_COMPLETION_TOKENS_PATTERN = re.compile(
        r"^(?:[\w-]+\.)*(o1|o3|gpt-5|gpt-6)", re.IGNORECASE
    )

    def _wrap_thinking_by_reasoning_content(
        self, delta: dict, is_reasoning: bool
    ) -> tuple[str, bool]:
        """
        Override base wrapper to support both legacy 'reasoning_content' and
        newer 'reasoning' fields (e.g., vLLM >= 0.17.1), emitting <think> blocks
        compatible with Dify's downstream filters.
        """
        # Prefer the new key when present, otherwise fall back to legacy
        reasoning_piece = delta.get("reasoning") or delta.get("reasoning_content") or ""
        content_piece = delta.get("content") or ""
        output = ""
        if len(reasoning_piece) > 0:
            if not is_reasoning:
                # Open a think block on first reasoning token
                output += f"<think>\n{reasoning_piece}"
                is_reasoning = True
            else:
                # Continue streaming inside the think block
                output += str(reasoning_piece)

        if is_reasoning:
            # delta without reasoning/content should just close the block
            if len(reasoning_piece) == 0 and len(content_piece) == 0:
                is_reasoning = False
                output += "\n</think>"
            # sometimes reasoning_piece is not empty and content_piece is not empty. but if content_piece is not empty, then we should not close the think block
            if len(content_piece) > 0:
                is_reasoning = False
                output += f"\n</think>{content_piece}"
        elif len(content_piece) > 0:
            output += content_piece

        return output, is_reasoning

    @staticmethod
    def _wrap_non_stream_reasoning_content(message: dict, content: str) -> str:
        reasoning_piece = message.get("reasoning") or message.get("reasoning_content")
        if not reasoning_piece:
            return content
        if content.startswith("<think>"):
            return content
        return f"<think>\n{reasoning_piece}\n</think>{content or ''}"

    # Timeout for validation requests: (connect_timeout, read_timeout) in seconds
    _VALIDATE_TIMEOUT = (10, 300)

    @staticmethod
    def _needs_max_completion_tokens(m: str) -> bool:
        return bool(OpenAILargeLanguageModel._NEEDS_MAX_COMPLETION_TOKENS_PATTERN.match(m))

    @staticmethod
    def _raise_credentials_error(response: requests.Response) -> None:
        """Raise a CredentialsValidateFailedError with response details."""
        raise CredentialsValidateFailedError(
            f"Credentials validation failed with status code {response.status_code} "
            f"and response body {response.text}"
        )

    def validate_credentials(self, model: str, credentials: dict) -> None:
        """Validate credentials with fallback handling for multiple error scenarios.

        1) Try base validation first (keeps upstream compatibility).
        2) If it fails due to too-small token floor on Responses API
           (e.g., "Invalid 'max_output_tokens' ... integer_below_min_value"),
           retry once with a safe minimum of 16 using the appropriate endpoint/param.
        3) If it fails due to thinking/budget_tokens requirements
           (e.g., Poe API requiring budget_tokens for Claude models),
           retry with thinking explicitly disabled.
        """
        # When max_completion_tokens is explicitly requested, validate directly
        # instead of letting the base class fail with max_tokens first.
        param_pref = credentials.get("token_param_name", "auto")
        endpoint_model = credentials.get("endpoint_model_name") or model
        if param_pref == "max_completion_tokens" or (
            param_pref == "auto" and self._needs_max_completion_tokens(endpoint_model)
        ):
            self._retry_with_safe_min_tokens(model, credentials)
            return

        try:
            return super().validate_credentials(model, credentials)
        except CredentialsValidateFailedError as e:
            msg = str(e)

            # --- Retry path 1: token parameter incompatibility ---
            should_retry_floor = (
                "Invalid 'max_output_tokens'" in msg or "integer_below_min_value" in msg
            )
            if should_retry_floor:
                self._retry_with_safe_min_tokens(model, credentials)
                return

            # --- Retry path 2: thinking / budget_tokens constraints ---
            should_retry_thinking = "budget_tokens" in msg or "thinking" in msg
            if should_retry_thinking:
                self._retry_with_thinking_disabled(model, credentials)
                return

            # Propagate unrelated validation errors
            raise

    def _retry_with_safe_min_tokens(self, model: str, credentials: dict) -> None:
        """Retry validation with a safe minimum token count for Responses API."""
        endpoint_url = credentials.get("endpoint_url")
        if not endpoint_url:
            raise CredentialsValidateFailedError("Missing endpoint_url in credentials")

        api_key = credentials.get("api_key")
        extra_headers = credentials.get("extra_headers") or {}
        client = OpenAI(api_key=api_key, base_url=endpoint_url, default_headers=extra_headers)

        endpoint_model = credentials.get("endpoint_model_name") or model
        mode = credentials.get("mode", "chat")

        param_pref = credentials.get("token_param_name", "auto")
        use_max_completion = param_pref == "max_completion_tokens" or (
            param_pref == "auto" and self._needs_max_completion_tokens(endpoint_model)
        )

        SAFE_MIN_TOKENS = 16

        # `stream_mode_auth` is read by the base implementation, which validate_credentials()
        # skips for o1/o3/gpt-5 models via its early return. Honour it here so the setting is
        # not silently ignored for exactly the models that take this path.
        use_stream = credentials.get("stream_mode_auth", "not_use") == "use"

        try:
            if mode == "chat":
                if use_max_completion:
                    response = client.chat.completions.create(
                        model=endpoint_model,
                        messages=[{"role": "user", "content": "ping"}],
                        max_completion_tokens=SAFE_MIN_TOKENS,
                        stream=use_stream,
                    )
                else:
                    response = client.chat.completions.create(
                        model=endpoint_model,
                        messages=[{"role": "user", "content": "ping"}],
                        max_tokens=SAFE_MIN_TOKENS,
                        stream=use_stream,
                    )
            else:
                response = client.completions.create(
                    model=endpoint_model,
                    prompt="ping",
                    max_tokens=SAFE_MIN_TOKENS,
                    stream=use_stream,
                )

            if use_stream:
                # Pull the first chunk so transport and auth failures surface as a
                # validation error instead of leaving an unread stream behind.
                try:
                    for _ in response:
                        break
                finally:
                    response.close()
        except Exception as sub_e:
            raise CredentialsValidateFailedError(str(sub_e)) from sub_e

    def _retry_with_thinking_disabled(self, model: str, credentials: dict) -> None:
        """Retry validation with thinking explicitly disabled for APIs
        that enforce thinking-mode parameters (e.g., Poe API)."""
        headers = {"Content-Type": "application/json"}

        api_key = credentials.get("api_key")
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        endpoint_url = credentials["endpoint_url"]
        if not endpoint_url.endswith("/"):
            endpoint_url += "/"

        # The `or 5` fallback handles cases where the credential value is set
        # but empty (e.g., "" or None from user input).
        validate_max_tokens = int(credentials.get("validate_credentials_max_tokens", 5) or 5)
        data: dict = {
            "model": credentials.get("endpoint_model_name", model),
            "max_tokens": validate_max_tokens,
            "thinking": {"type": "disabled"},
        }

        completion_type = LLMMode.value_of(credentials["mode"])

        if completion_type is LLMMode.CHAT:
            data["messages"] = [{"role": "user", "content": "ping"}]
            endpoint_url = urljoin(endpoint_url, "chat/completions")
        elif completion_type is LLMMode.COMPLETION:
            data["prompt"] = "ping"
            endpoint_url = urljoin(endpoint_url, "completions")
        else:
            raise ValueError("Unsupported completion type for model configuration.")

        try:
            response = requests.post(
                endpoint_url,
                headers=headers,
                json=data,
                timeout=self._VALIDATE_TIMEOUT,
            )
            if response.status_code != 200:
                self._raise_credentials_error(response)
        except CredentialsValidateFailedError:
            raise
        except Exception as ex:
            raise CredentialsValidateFailedError(
                f"An error occurred during credentials validation: {ex!s}"
            ) from ex

    def get_customizable_model_schema(
        self, model: str, credentials: Mapping | dict
    ) -> AIModelEntity:
        entity = super().get_customizable_model_schema(model, credentials)

        structured_output_support = credentials.get("structured_output_support", "not_supported")
        if structured_output_support in {"supported", "native", "native_with_prompt"}:
            if ModelFeature.STRUCTURED_OUTPUT not in entity.features:
                entity.features.append(ModelFeature.STRUCTURED_OUTPUT)

            entity.parameter_rules.append(
                ParameterRule(
                    name=DefaultParameterName.RESPONSE_FORMAT.value,
                    label=I18nObject(en_us="Response Format", zh_hans="回复格式"),
                    help=I18nObject(
                        en_us="Specifying the format that the model must output.",
                        zh_hans="指定模型必须输出的回复格式。",
                    ),
                    type=ParameterType.STRING,
                    options=["text", "json_object", "json_schema"],
                    required=False,
                )
            )
            entity.parameter_rules.append(
                ParameterRule(
                    name=DefaultParameterName.JSON_SCHEMA.value,
                    use_template=DefaultParameterName.JSON_SCHEMA.value,
                )
            )

        if "display_name" in credentials and credentials["display_name"] != "":
            entity.label = I18nObject(
                en_us=credentials["display_name"], zh_hans=credentials["display_name"]
            )

        # Configure thinking mode parameter based on model support
        agent_thought_support = credentials.get("agent_thought_support", "not_supported")

        # Add AGENT_THOUGHT feature if thinking mode is supported (either mode)
        if (
            agent_thought_support in ["supported", "only_thinking_supported"]
            and ModelFeature.AGENT_THOUGHT not in entity.features
        ):
            entity.features.append(ModelFeature.AGENT_THOUGHT)

        # Only add the enable_thinking parameter if the model supports both modes
        # If only_thinking_supported, the parameter is not needed (forced behavior)
        if agent_thought_support == "supported":
            entity.parameter_rules.append(
                ParameterRule(
                    name="enable_thinking",
                    label=I18nObject(en_us="Thinking mode", zh_hans="思考模式"),
                    help=I18nObject(
                        en_us="Whether to enable thinking mode, applicable to various thinking mode models deployed on reasoning frameworks such as vLLM and SGLang, for example Qwen3.",
                        zh_hans="是否开启思考模式，适用于vLLM和SGLang等推理框架部署的多种思考模式模型，例如Qwen3。",
                    ),
                    type=ParameterType.BOOLEAN,
                    required=False,
                )
            )

        if agent_thought_support in ["supported", "only_thinking_supported"]:
            entity.parameter_rules.append(
                ParameterRule(
                    name="reasoning_format",
                    label=I18nObject(en_us="Reasoning Format", zh_hans="推理格式"),
                    help=I18nObject(
                        en_us="Specifies the format in which the model must output reasoning.",
                        zh_hans="指定模型必须输出的推理格式。",
                    ),
                    type=ParameterType.STRING,
                    options=["none", "auto", "deepseek", "deepseek-legacy"],
                    required=False,
                )
            )
            entity.parameter_rules.append(
                ParameterRule(
                    name="reasoning_effort",
                    label=I18nObject(en_us="Reasoning effort", zh_hans="推理工作"),
                    help=I18nObject(
                        en_us="Constrains effort on reasoning for reasoning models. "
                        "Not every level is accepted by every model — 'none' and 'xhigh' in "
                        "particular are only supported by newer OpenAI reasoning models. The "
                        "upstream endpoint validates the value.",
                        zh_hans="限制推理模型的推理工作。并非所有模型都接受全部级别，"
                        "其中 none 与 xhigh 仅较新的 OpenAI 推理模型支持，具体由上游端点校验。",
                    ),
                    type=ParameterType.STRING,
                    options=["none", "minimal", "low", "medium", "high", "xhigh"],
                    required=False,
                )
            )

        # Configure web search parameter if supported
        web_search_support = credentials.get("web_search_support", "not_supported")
        api_type = credentials.get("api_type", "chat_completions")
        if web_search_support != "not_supported" or api_type == "responses":
            entity.parameter_rules.append(
                ParameterRule(
                    name="web_search",
                    label=I18nObject(en_us="Web Search", zh_hans="联网搜索"),
                    help=I18nObject(
                        en_us="Whether to enable web search. When enabled, the model will search the internet for relevant information to generate responses.",
                        zh_hans="是否启用联网搜索。启用后，模型将搜索互联网以获取相关信息来生成回复。",
                    ),
                    type=ParameterType.BOOLEAN,
                    required=False,
                    default=False,
                )
            )

        entity.parameter_rules.append(
            ParameterRule(
                name="extra_headers",
                label=I18nObject(en_us="Extra Headers", zh_hans="额外请求头"),
                help=I18nObject(
                    en_us=(
                        'JSON object of HTTP request headers sent with each invocation. '
                        'Values support Dify variables, e.g. '
                        '{"x-opencode-session": "{{#sys.conversation_id#}}"}'
                    ),
                    zh_hans=(
                        "随每次调用发送的 HTTP 请求头 JSON 对象。"
                        "值支持 Dify 变量，例如 "
                        '{"x-opencode-session": "{{#sys.conversation_id#}}"}'
                    ),
                ),
                type=ParameterType.STRING,
                required=False,
            )
        )

        if api_type == "responses":
            entity.parameter_rules.append(
                ParameterRule(
                    name="web_search_allowed_domains",
                    label=I18nObject(en_us="Allowed Domains", zh_hans="允许的搜索域名"),
                    help=I18nObject(
                        en_us="Comma or newline-separated list of allowed domains for web search results (e.g., openai.com, github.com). Max 100 domains. Requires Responses API.",
                        zh_hans="允许的搜索域名列表，支持逗号或换行分隔（例如 openai.com, github.com）。最多 100 个域名。需要 Responses API。",
                    ),
                    type=ParameterType.STRING,
                    required=False,
                )
            )
            entity.parameter_rules.append(
                ParameterRule(
                    name="web_search_blocked_domains",
                    label=I18nObject(en_us="Blocked Domains", zh_hans="屏蔽的搜索域名"),
                    help=I18nObject(
                        en_us="Comma or newline-separated list of blocked domains for web search results (e.g., reddit.com, quora.com). Max 100 domains. Requires Responses API.",
                        zh_hans="屏蔽的搜索域名列表，支持逗号或换行分隔（例如 reddit.com, quora.com）。最多 100 个域名。需要 Responses API。",
                    ),
                    type=ParameterType.STRING,
                    required=False,
                )
            )
            entity.parameter_rules.append(
                ParameterRule(
                    name="web_search_context_size",
                    label=I18nObject(en_us="Search Context Size", zh_hans="搜索上下文大小"),
                    help=I18nObject(
                        en_us="Controls amount of web search result context provided to model ('low', 'medium', 'high'). Requires Responses API.",
                        zh_hans="控制提供给模型的网络搜索结果上下文量（'low', 'medium', 'high'）。需要 Responses API。",
                    ),
                    type=ParameterType.STRING,
                    options=["medium", "low", "high"],
                    required=False,
                )
            )
            entity.parameter_rules.append(
                ParameterRule(
                    name="web_search_user_country",
                    label=I18nObject(en_us="Search User Country", zh_hans="搜索用户国家/地区"),
                    help=I18nObject(
                        en_us="Optional 2-letter ISO country code (e.g., US, JP) to refine search location. Requires Responses API.",
                        zh_hans="可选的 2 位 ISO 国家/地区代码（例如 US、JP）以优化搜索地理位置。需要 Responses API。",
                    ),
                    type=ParameterType.STRING,
                    required=False,
                )
            )

        # Register VIDEO/AUDIO/DOCUMENT features when the corresponding credential is enabled.
        # Without these on entity.features, Dify host filters out non-image attachments
        # before they reach _convert_prompt_message_to_dict, causing silent drop.
        for credential_key, feature in (
            ("video_support", ModelFeature.VIDEO),
            ("audio_support", ModelFeature.AUDIO),
            ("document_support", ModelFeature.DOCUMENT),
        ):
            if (
                credentials.get(credential_key, "no_support") == "support"
                and feature not in entity.features
            ):
                entity.features.append(feature)

        # The stream_function_calling credential was carried over from the
        # legacy built-in runtime but its feature declaration was never ported
        # to get_customizable_model_schema. Without STREAM_TOOL_CALL on
        # entity.features, Agent nodes always invoke the model non-streaming,
        # ignoring this setting entirely.
        if (
            credentials.get("stream_function_calling", "not_supported") == "supported"
            and ModelFeature.STREAM_TOOL_CALL not in entity.features
        ):
            entity.features.append(ModelFeature.STREAM_TOOL_CALL)

        return entity

    @classmethod
    def _drop_analyze_channel(cls, prompt_messages: List[PromptMessage]) -> None:
        """
        Remove thinking content from assistant messages for better performance.

        Uses early exit and pre-compiled regex to minimize overhead.
        Args:
            prompt_messages:

        Returns:

        """
        for p in prompt_messages:
            # Early exit conditions
            if not isinstance(p, AssistantPromptMessage):
                continue
            if not isinstance(p.content, str):
                continue
            # Quick check to avoid regex if not needed
            if "<think>" not in p.content:
                continue

            # Only perform regex substitution when necessary
            new_content = cls._THINK_PATTERN.sub("", p.content)
            # Only update if changed
            if new_content != p.content:
                p.content = new_content

    def _convert_prompt_message_to_dict(
        self, message: PromptMessage, credentials: Optional[dict] = None
    ) -> dict:
        # The base SDK does not convert content lists for system messages. For user
        # messages it only handles TEXT and IMAGE, silently dropping VIDEO / AUDIO /
        # DOCUMENT. Extend it so the same OpenAI-compatible request shape carries the
        # additional modalities. The encoding follows what each provider accepts:
        #   - VIDEO: video_url with a data URI (mime_type carried in the URI).
        #     Providers that define the video_url content part (vLLM, LiteLLM
        #     hosted_vllm, ...) decode the video correctly. #3090 used image_url
        #     with a video data URI for Vertex Gemini via LiteLLM; that path
        #     silently fails on backends that don't have an image decoder for
        #     the video MIME (vLLM rejects with "Failed to load image"). Sending
        #     video_url with the same data URI matches what the vLLM and
        #     LiteLLM-vLLM providers expect.
        #   - AUDIO: image_url with a data URI (mime_type carried in the URI).
        #     Some providers accept input_audio instead, but image_url with
        #     the audio MIME is the conservative default that Vertex Gemini
        #     and others convert to inline_data.
        #   - DOCUMENT: the OpenAI Files-compatible "file" part with file_data set
        #     to the data URI.
        if isinstance(message, (SystemPromptMessage, UserPromptMessage)) and isinstance(
            message.content, list
        ):
            sub_messages: list[dict] = []
            for c in message.content:
                if c.type == PromptMessageContentType.TEXT:
                    sub_messages.append({"type": "text", "text": c.data})
                elif c.type == PromptMessageContentType.IMAGE:
                    image_c: ImagePromptMessageContent = c
                    sub_messages.append(
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": image_c.data,
                                "detail": image_c.detail.value,
                            },
                        }
                    )
                elif c.type == PromptMessageContentType.VIDEO:
                    video_c: VideoPromptMessageContent = c
                    sub_messages.append(
                        {
                            "type": "video_url",
                            "video_url": {"url": video_c.data},
                        }
                    )
                elif c.type == PromptMessageContentType.AUDIO:
                    audio_c: AudioPromptMessageContent = c
                    sub_messages.append(
                        {
                            "type": "image_url",
                            "image_url": {"url": audio_c.data},
                        }
                    )
                elif c.type == PromptMessageContentType.DOCUMENT:
                    doc_c: DocumentPromptMessageContent = c
                    sub_messages.append(
                        {
                            "type": "file",
                            "file": {
                                "file_data": doc_c.data,
                                "filename": doc_c.filename or "document",
                            },
                        }
                    )
            message_dict: dict = {"role": message.role.value, "content": sub_messages}
            if message.name:
                message_dict["name"] = message.name
            return message_dict
        return super()._convert_prompt_message_to_dict(message, credentials)

    @staticmethod
    def _parse_extra_headers(raw: Any) -> dict[str, str]:
        if raw is None:
            return {}
        if isinstance(raw, dict):
            return {str(key): str(value) for key, value in raw.items()}
        if isinstance(raw, str):
            value = raw.strip()
            if not value:
                return {}
            try:
                parsed = json.loads(value)
            except json.JSONDecodeError as exc:
                raise InvokeError(
                    "extra_headers must be a JSON object of header names to values"
                ) from exc
            if not isinstance(parsed, dict):
                raise InvokeError("extra_headers must be a JSON object")
            return {str(key): str(value) for key, value in parsed.items()}
        raise InvokeError("extra_headers must be a JSON object or JSON string")

    def _apply_extra_headers(self, credentials: dict, model_parameters: dict) -> dict:
        """Return credentials with model-parameter headers merged in.

        Works on a copy rather than writing into the caller's dict: a per-invocation
        header must not outlive its invocation, or one conversation's session header
        would leak into later requests that never set it.
        """
        raw_extra_headers = model_parameters.pop("extra_headers", None)
        if raw_extra_headers is None:
            return credentials

        parsed_headers = self._parse_extra_headers(raw_extra_headers)
        if not parsed_headers:
            return credentials

        existing_headers = credentials.get("extra_headers")
        if existing_headers:
            merged_headers = {
                **self._parse_extra_headers(existing_headers),
                **parsed_headers,
            }
        else:
            merged_headers = parsed_headers
        return {**credentials, "extra_headers": merged_headers}

    def _apply_dify_metadata_headers(self, credentials: dict, user: Optional[str]) -> dict:
        """Attach Dify's app and end-user IDs as request headers when opted in.

        Gateways and self-hosted proxies use these headers to attribute traffic and
        spend to a Dify app without parsing the prompt. The feature is opt-in, so
        existing configurations send exactly the same requests as before.
        """
        if credentials.get("enable_request_metadata") != "enabled":
            return credentials

        metadata_headers: dict[str, str] = {}
        app_id = _current_app_id()
        if app_id:
            metadata_headers[DIFY_APP_ID_HEADER] = app_id
        if user:
            metadata_headers[DIFY_USER_ID_HEADER] = user
        if not metadata_headers:
            return credentials

        return {
            **credentials,
            "extra_headers": {
                **self._parse_extra_headers(credentials.get("extra_headers")),
                **metadata_headers,
            },
        }

    @staticmethod
    def _prepend_schema_prompt(
        prompt_messages: list[PromptMessage],
        json_schema: str,
        target: Optional[PromptMessage] = None,
    ) -> list[PromptMessage]:
        structured_output_prompt = (
            "Your response must be a JSON object that validates against the following JSON schema, and nothing else.\n"
            f"JSON Schema: ```json\n{json_schema}\n```"
        )

        target = target or next(
            (p for p in prompt_messages if p.role == PromptMessageRole.SYSTEM), None
        )
        if not target:
            return [SystemPromptMessage(content=structured_output_prompt), *prompt_messages]
        if isinstance(target.content, list):
            content = [
                TextPromptMessageContent(data=structured_output_prompt + "\n\n"),
                *target.content,
            ]
        else:
            content = structured_output_prompt + "\n\n" + (target.content or "")
        # Callers can reuse their messages, so replace the target with a copy.
        return [
            p.model_copy(update={"content": content}) if p is target else p
            for p in prompt_messages
        ]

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
        credentials = self._apply_dify_metadata_headers(credentials, user)
        credentials = self._apply_extra_headers(credentials, model_parameters)

        if credentials.get("api_type") == "responses":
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
        output_mode = credentials.get("structured_output_support")
        wants_schema = model_parameters.get("response_format") == "json_schema"
        json_schema_str = model_parameters.get("json_schema")
        if wants_schema and output_mode in {"native", "native_with_prompt"} and json_schema_str:
            # Dify can send a bare schema for Gemini models. Chat Completions needs a name.
            schema = json.loads(json_schema_str)
            if not isinstance(schema, dict):
                raise ValueError("JSON Schema must be an object")
            if "schema" not in schema:
                schema = {"schema": schema}
            if "name" not in schema:
                schema["name"] = "llm_response"
                model_parameters["json_schema"] = json.dumps(schema, ensure_ascii=False)
            if output_mode == "native_with_prompt":
                # The base SDK sends only the first message to /completions.
                is_completion = credentials.get("mode") == LLMMode.COMPLETION.value
                prompt_messages = self._prepend_schema_prompt(
                    prompt_messages,
                    json.dumps(schema["schema"], ensure_ascii=False),
                    target=prompt_messages[0] if is_completion else None,
                )
        elif wants_schema and output_mode == "supported":
            # Preserve prompt guidance and JSON object transport for existing endpoints.
            model_parameters.pop("json_schema", None)
            if json_schema_str:
                prompt_messages = self._prepend_schema_prompt(prompt_messages, json_schema_str)

            model_parameters["response_format"] = "json_object"

        # Handle thinking mode based on model support configuration
        agent_thought_support = credentials.get("agent_thought_support", "not_supported")
        enable_thinking_value = None
        if agent_thought_support == "only_thinking_supported":
            # Force enable thinking mode
            enable_thinking_value = True
        elif agent_thought_support == "not_supported":
            # Force disable thinking mode
            enable_thinking_value = False
        else:
            # Both modes supported - use user's preference
            user_enable_thinking = model_parameters.pop("enable_thinking", None)
            if user_enable_thinking is not None:
                enable_thinking_value = bool(user_enable_thinking)

        compatibility_mode = credentials.get("compatibility_mode", "strict")
        # Default to strict mode, only switch to extended if explicitly set
        strict_compatibility_value: bool = compatibility_mode != "extended"

        if enable_thinking_value is not None and strict_compatibility_value is False:
            # Only apply when `strict_compatibility_value` is False since
            # `chat_template_kwargs` , `thinking` and `enable_thinking` are non-standard parameters.

            chat_template_kwargs = model_parameters.setdefault("chat_template_kwargs", {})
            # Support vLLM/SGLang format (chat_template_kwargs)
            chat_template_kwargs["enable_thinking"] = enable_thinking_value
            chat_template_kwargs["thinking"] = enable_thinking_value

            # Support Zhipu AI API format (top-level thinking parameter)
            # This allows compatibility with Zhipu's official API format: {"thinking": {"type": "enabled/disabled"}}
            model_parameters["thinking"] = {
                "type": "enabled" if enable_thinking_value else "disabled"
            }

            # Support top-level `enable_thinking` parameter
            # This allows compatibility API format: {"enable_thinking": False/True}
            model_parameters["enable_thinking"] = enable_thinking_value

        reasoning_format_value = model_parameters.pop("reasoning_format", None)
        if reasoning_format_value is not None and strict_compatibility_value is False:
            model_parameters["reasoning_format"] = reasoning_format_value

        reasoning_effort_value = model_parameters.pop("reasoning_effort", None)
        if reasoning_effort_value is not None:
            # reasoning_effort is a standard OpenAI Chat Completions parameter.
            # Forward it whenever the user sets it, independently of the
            # thinking-mode toggle: the toggle only governs the non-standard
            # vLLM/SGLang-style thinking parameters, not this one.
            model_parameters["reasoning_effort"] = reasoning_effort_value
            if enable_thinking_value is True and strict_compatibility_value is False:
                # Also propagate to chat_template_kwargs for runtimes that read
                # template kwargs (e.g., llama.cpp). Only apply when
                # `strict_compatibility_value` is False since
                # `chat_template_kwargs` is a non-standard parameter.
                chat_template_kwargs = model_parameters.setdefault("chat_template_kwargs", {})
                chat_template_kwargs["reasoning_effort"] = reasoning_effort_value

        # Handle web search based on credential configuration
        web_search_support = credentials.get("web_search_support", "not_supported")
        enable_web_search = model_parameters.pop("web_search", False)
        if enable_web_search and web_search_support != "not_supported":
            if web_search_support == "tool_standard":
                # Standard tools format: {"type": "web_search", "web_search": {"enable": true}}
                # Used by ZhipuAI, Baichuan, etc.
                web_search_tool = {
                    "type": "web_search",
                    "web_search": {"enable": True},
                }
                if "tools" in model_parameters:
                    model_parameters["tools"].append(web_search_tool)
                else:
                    model_parameters["tools"] = [web_search_tool]
            elif web_search_support == "tool_simple":
                # Simple tools format: {"type": "web_search"}
                # Used by Volcengine, etc.
                web_search_tool = {"type": "web_search"}
                if "tools" in model_parameters:
                    model_parameters["tools"].append(web_search_tool)
                else:
                    model_parameters["tools"] = [web_search_tool]
            elif web_search_support == "parameter":
                # Parameter format: top-level web_search parameter
                model_parameters["web_search"] = True

        # Remove thinking content from assistant messages for better performance.
        with suppress(Exception):
            self._drop_analyze_channel(prompt_messages)

        # Map token parameter name when needed (Responses API style)
        # Auto-detection must look at the model the endpoint actually receives, which is
        # `endpoint_model_name` when set. validate_credentials() and the Responses API path
        # already resolve it this way; using the Dify-side display name here made the same
        # credentials validate as max_completion_tokens but invoke with max_tokens.
        param_pref = credentials.get("token_param_name", "auto")
        endpoint_model = credentials.get("endpoint_model_name") or model

        use_max_completion = (param_pref == "max_completion_tokens") or (
            param_pref == "auto" and self._needs_max_completion_tokens(endpoint_model)
        )

        if use_max_completion:
            # Only map if caller didn't already provide max_completion_tokens
            if "max_completion_tokens" not in model_parameters and "max_tokens" in model_parameters:
                model_parameters["max_completion_tokens"] = model_parameters.pop("max_tokens")

        # The base SDK adds a top-level "user" to the request body whenever user is truthy.
        # Some OpenAI-compatible gateways reject that optional parameter outright, so allow
        # the credential to suppress it. Default keeps today's behaviour: user is still sent.
        if credentials.get("user_identity_support", "support") == "no_support":
            user = None

        # Request usage in streaming responses so Dify reports the real
        # prompt/completion token counts. OpenAI-compatible servers (vLLM,
        # SGLang, llama.cpp, ...) only emit `usage` in the final stream chunk
        # when the client sends `stream_options: {include_usage: true}`.
        # Without it, the base SDK falls back to `_num_tokens_from_string`
        # against the first message only, which undercounts multi-message
        # prompts (e.g. a long user prompt after a system prompt).
        # Allow opt-out via a credential for gateways that reject the field.
        include_usage = credentials.get("stream_include_usage", "enabled") != "disabled"
        if stream and include_usage and "stream_options" not in model_parameters:
            model_parameters["stream_options"] = {"include_usage": True}

        # Only opt in on gateways that accept top-level cache_control on Chat Completions.
        is_chat = credentials.get("mode") == LLMMode.CHAT.value
        prompt_cache = credentials.get("prompt_cache")
        if is_chat and prompt_cache in ("auto", "auto_1h"):
            cache_control = {"type": "ephemeral"}
            if prompt_cache == "auto_1h":
                cache_control["ttl"] = "1h"
            model_parameters.setdefault("cache_control", cache_control)

        result = super()._invoke(
            model, credentials, prompt_messages, model_parameters, tools, stop, stream, user
        )

        # Chat templates such as Qwen3.5's prefill `<think>\n` in the prompt, so the model
        # output starts with reasoning and only contains the closing tag. This can happen
        # even when thinking is disabled here, because strict mode does not send the switch.
        if is_chat and not stream:
            result = self._restore_prefilled_think_tag(result)

        # Filter thinking content from responses if thinking mode is disabled
        # This is necessary for models like Minimax M2.1 that don't support server-side thinking control
        if enable_thinking_value is False:
            if stream:
                return self._filter_thinking_stream(result)
            else:
                return self._filter_thinking_result(result)

        # A stream must decide before the closing tag arrives, so only trust an explicit
        # switch: hybrid models may default to non-thinking when it is left unset.
        if is_chat and stream and enable_thinking_value is True:
            return self._restore_prefilled_think_stream(result)

        return result

    @classmethod
    def _fenced_regions(cls, content: str) -> list[tuple[int, int]]:
        """Half-open [start, end) spans of Markdown fenced code blocks.

        Both backtick and tilde fences count, and a closing fence must use the same
        character and be at least as long as the opening one. An unterminated fence
        runs to the end of the response.
        """
        regions: list[tuple[int, int]] = []
        pos = 0
        open_start = -1
        open_marker = ""
        while True:
            match = cls._FENCE_PATTERN.search(content, pos)
            if match is None:
                break
            marker = match.group(1)
            if open_start < 0:
                open_start, open_marker = match.start(), marker
            elif marker[0] == open_marker[0] and len(marker) >= len(open_marker):
                regions.append((open_start, match.end()))
                open_start, open_marker = -1, ""
            pos = match.end()
        if open_start >= 0:
            regions.append((open_start, len(content)))
        return regions

    @classmethod
    def _find_think_end(cls, content: str, start: int) -> int | None:
        """Index just past the first `</think>` outside a code fence, or None."""
        regions = cls._fenced_regions(content)
        for match in cls._THINK_END.finditer(content, start):
            if not any(begin <= match.start() < end for begin, end in regions):
                return match.end()
        return None

    @classmethod
    def _find_prefilled_think_end(cls, content: str) -> re.Match | None:
        """First standalone `</think>` that is not quoted inside a code fence.

        The chat template ends reasoning with the closing tag on its own line, which keeps
        a literal `</think>` inside prose or JSON strings from being read as reasoning.
        Reasoning may also quote a fenced `</think>` before the real delimiter, so an
        in-fence candidate is skipped instead of blocking restoration outright.
        """
        regions = cls._fenced_regions(content)
        for match in cls._PREFILLED_THINK_END.finditer(content):
            if not any(begin <= match.start() < end for begin, end in regions):
                return match
        return None

    @classmethod
    def _restore_prefilled_think_tag(cls, result: LLMResult) -> LLMResult:
        """Restore the opening think tag when the chat template prefilled it."""
        if not isinstance(result, LLMResult) or not result.message:
            return result
        content = result.message.content
        if not isinstance(content, str):
            return result
        opening = content.find("<think>")
        closing = cls._find_prefilled_think_end(content)
        if closing and (opening < 0 or closing.start() < opening):
            result.message.content = "<think>\n" + content
        return result

    @classmethod
    def _strip_think_blocks(cls, content: str) -> str:
        """Drop every `<think>...</think>` block, ending each at a real delimiter.

        Restoration and filtering have to agree on where reasoning ends, otherwise a
        closing tag quoted inside a fenced example truncates the block early and leaves
        the rest of the reasoning in the answer.
        """
        parts: list[str] = []
        pos = 0
        while True:
            opening = content.find("<think>", pos)
            if opening < 0:
                parts.append(content[pos:])
                return "".join(parts)
            end = cls._find_think_end(content, opening + len("<think>"))
            if end is None:
                # Unclosed block: keep it verbatim, as the non-greedy pattern did.
                parts.append(content[pos:])
                return "".join(parts)
            parts.append(content[pos:opening])
            # The previous pattern also swallowed the whitespace that followed the tag.
            rest = content[end:]
            pos = end + (len(rest) - len(rest.lstrip()))

    @staticmethod
    def _restore_prefilled_think_stream(stream: Generator) -> Generator:
        """Prepend the opening think tag when a thinking stream starts without one."""
        held: list | None = []
        head = ""
        for chunk in stream:
            if held is None:
                yield chunk
                continue
            held.append(chunk)
            if isinstance(chunk.delta.message.content, str):
                head += chunk.delta.message.content
            # Hold the first few characters so a split `<think>` or `</think>` is recognized.
            stripped = head.lstrip()
            if not stripped or (
                len(stripped) < len("</think>")
                and ("<think>".startswith(stripped) or "</think>".startswith(stripped))
            ):
                continue
            if not stripped.startswith("<think>"):
                first = next(
                    c.delta.message
                    for c in held
                    if isinstance(c.delta.message.content, str) and c.delta.message.content.strip()
                )
                first.content = "<think>\n" + first.content
            yield from held
            held = None
        if held:
            yield from held

    def _filter_thinking_result(self, result: LLMResult) -> LLMResult:
        """Filter thinking content from non-streaming result"""
        if result.message and result.message.content:
            content = result.message.content
            if isinstance(content, str) and "<think>" in content:
                filtered_content = self._strip_think_blocks(content)
                if filtered_content != content:
                    result.message.content = filtered_content
        return result

    def _filter_thinking_stream(self, stream: Generator) -> Generator:
        """Filter thinking content from streaming result"""
        buffer = ""
        in_thinking = False
        strip_leading_whitespace = False
        held_chunk = None

        for chunk in stream:
            if chunk.delta and chunk.delta.message and chunk.delta.message.content:
                content = chunk.delta.message.content
                buffer += content

                if not in_thinking:
                    # Detect start of thinking block
                    if buffer.startswith("<think>"):
                        in_thinking = True
                        held_chunk = None
                    elif "<think>".startswith(buffer):
                        # The opening tag may be split across chunks, e.g. "<" + "think>"
                        held_chunk = chunk
                        continue

                if in_thinking:
                    # Detect end of thinking block
                    if "</think>" not in buffer:
                        continue
                    # Remove thinking block and continue with remaining content
                    end_idx = buffer.find("</think>") + len("</think>")
                    buffer = buffer[end_idx:]
                    in_thinking = False
                    strip_leading_whitespace = True

                # Skip whitespace after </think>, which may arrive in later chunks
                if strip_leading_whitespace:
                    buffer = buffer.lstrip()
                    if not buffer:
                        continue
                    strip_leading_whitespace = False

                held_chunk = None
                chunk.delta.message.content = buffer
                buffer = ""
                yield chunk
            else:
                # Flush content held as a possible opening tag before chunks without content,
                # such as the final chunk with finish_reason and usage
                if held_chunk is not None:
                    held_chunk.delta.message.content = buffer
                    yield held_chunk
                    held_chunk = None
                    buffer = ""
                # Yield chunks without content as-is
                yield chunk

        # Flush content held as a possible opening tag when the stream ends
        if held_chunk is not None:
            held_chunk.delta.message.content = buffer
            yield held_chunk

    def _handle_generate_response(
        self,
        model: str,
        credentials: dict,
        response: requests.Response,
        prompt_messages: list[PromptMessage],
    ) -> LLMResult:
        """
        Handle non-streaming chat responses that need OpenAI-compatible normalization.

        Some OpenAI-compatible gateways, including LiteLLM-backed Azure deployments, may
        legitimately return tool calls without a `content` field. The SDK base class indexes
        `message["content"]` directly, which raises `KeyError('content')` in that case.
        vLLM/SGLang-compatible reasoning models can also return thinking traces in
        `message.reasoning` or `message.reasoning_content`, while the final answer remains in
        `message.content`.
        """
        response_json: dict = response.json()
        completion_type = LLMMode.value_of(credentials["mode"])
        choices = response_json.get("choices") or []
        if not choices:
            raise InvokeError("LLM response returned no choices")

        output = choices[0]
        message_id = response_json.get("id")

        response_content = ""
        tool_calls = None
        function_calling_type = credentials.get("function_calling_type", "no_call")

        if completion_type is LLMMode.CHAT:
            message = output.get("message") or {}
            raw_content = message.get("content")
            if isinstance(raw_content, str):
                response_content = raw_content
            elif raw_content is None:
                response_content = ""
            else:
                response_content = str(raw_content)

            response_content = self._wrap_non_stream_reasoning_content(message, response_content)

            if function_calling_type == "tool_call":
                tool_calls = message.get("tool_calls")
            elif function_calling_type == "function_call":
                tool_calls = message.get("function_call")
        elif completion_type is LLMMode.COMPLETION:
            raw_text = output.get("text", "")
            response_content = raw_text if isinstance(raw_text, str) else str(raw_text or "")

        assistant_message = AssistantPromptMessage(content=response_content, tool_calls=[])

        if tool_calls:
            if function_calling_type == "tool_call":
                assistant_message.tool_calls = self._extract_response_tool_calls(tool_calls)
            elif function_calling_type == "function_call":
                function_call = self._extract_response_function_call(tool_calls)
                assistant_message.tool_calls = [function_call] if function_call else []

        usage = response_json.get("usage")
        if usage:
            # Gateways differ here: most report prompt_tokens/completion_tokens,
            # Anthropic-compatible proxies report input_tokens/output_tokens, and
            # some report only total_tokens. Indexing the OpenAI names raised
            # KeyError on a response whose content was perfectly usable.
            prompt_tokens = usage.get("prompt_tokens", usage.get("input_tokens"))
            completion_tokens = usage.get("completion_tokens", usage.get("output_tokens"))
            if prompt_tokens is None:
                prompt_tokens = self._num_tokens_from_messages(prompt_messages, credentials=credentials)
            if completion_tokens is None:
                completion_tokens = self._num_tokens_from_string(assistant_message.content or "")
        else:
            prompt_tokens = self._num_tokens_from_messages(prompt_messages, credentials=credentials)
            completion_tokens = self._num_tokens_from_string(assistant_message.content or "")

        usage = self._calc_response_usage(model, credentials, prompt_tokens, completion_tokens)

        return LLMResult(
            id=message_id,
            model=response_json.get("model", model),
            message=assistant_message,
            usage=usage,
        )

    @staticmethod
    def _adapt_schema_for_structured_outputs(schema: dict) -> dict:
        """
        Adapt a JSON Schema for OpenAI Structured Outputs (Responses API).
        Requirements:
        1. All object schemas must specify 'additionalProperties': False
        2. All properties defined in an object must be listed in 'required'
        3. Optional properties have their type expanded to include 'null' (e.g. ['string', 'null'])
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
            schema["items"] = OpenAILargeLanguageModel._adapt_schema_for_structured_outputs(
                schema["items"]
            )

        # Handle objects
        is_object = (
            schema_type == "object"
            or (isinstance(schema_type, list) and "object" in schema_type)
            or "properties" in schema
        )
        if is_object:
            # Enforce additionalProperties: False as required by OpenAI Structured Outputs
            if "additionalProperties" not in schema or schema["additionalProperties"] is not False:
                schema["additionalProperties"] = False

            if "properties" in schema and isinstance(schema["properties"], dict):
                required = list(schema.get("required", []))
                new_properties = {}
                for key, prop in schema["properties"].items():
                    prop = dict(prop) if isinstance(prop, dict) else prop
                    if isinstance(prop, dict):
                        if key not in required:
                            # Convert fields not in 'required' to null union type to emulate optional
                            original_type = prop.get("type")
                            if original_type is None:
                                pass
                            elif isinstance(original_type, list):
                                if "null" not in original_type:
                                    prop["type"] = original_type + ["null"]
                            else:
                                prop["type"] = [original_type, "null"]
                            required.append(key)
                        new_properties[key] = (
                            OpenAILargeLanguageModel._adapt_schema_for_structured_outputs(prop)
                        )
                    else:
                        new_properties[key] = prop
                schema["properties"] = new_properties
                schema["required"] = required
        return schema

    def _create_openai_client(self, credentials: dict) -> OpenAI:
        api_key = credentials.get("api_key") or "dummy"
        endpoint_url = credentials.get("endpoint_url")
        base_url = None
        if endpoint_url:
            base_url = endpoint_url.rstrip("/")
            # Keep an already versioned base URL (/v1, /v3, ...) as given.
            if not re.search(r"/v\d+$", base_url):
                base_url += "/v1"
        extra_headers = credentials.get("extra_headers") or None
        return OpenAI(api_key=api_key, base_url=base_url, default_headers=extra_headers)

    @staticmethod
    def _normalize_domains(raw_domains: Any) -> list[str]:
        if raw_domains is None:
            return []
        if isinstance(raw_domains, str):
            candidates = re.split(r"[\s,\n\r]+", raw_domains)
        elif isinstance(raw_domains, (list, tuple)):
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
            host = parsed.netloc or parsed.path
            host = host.strip().lower().rstrip(".")
            if ":" in host:
                host = host.split(":", 1)[0]

            if not host:
                continue
            if not re.fullmatch(r"[a-z0-9.-]+", host):
                continue

            if host not in seen_domains:
                seen_domains.add(host)
                normalized_domains.append(host)

        return normalized_domains[:100]

    def _extract_responses_web_search_config(
        self, model_parameters: dict, credentials: dict
    ) -> Optional[dict[str, Any]]:
        enable_web_search = model_parameters.pop("web_search", False)
        allowed_domains = model_parameters.pop("web_search_allowed_domains", None)
        blocked_domains = model_parameters.pop("web_search_blocked_domains", None)
        context_size = model_parameters.pop("web_search_context_size", None)
        country = model_parameters.pop("web_search_user_country", None)

        if not enable_web_search:
            return None

        web_search_tool: dict[str, Any] = {"type": "web_search"}
        source_setting = credentials.get("web_search_sources") or ""
        sources = [source.strip() for source in source_setting.split(",") if source.strip()]
        if sources:
            web_search_tool["sources"] = sources

        filters: dict[str, Any] = {}
        norm_allowed = self._normalize_domains(allowed_domains)
        norm_blocked = self._normalize_domains(blocked_domains)
        if norm_allowed:
            filters["allowed_domains"] = norm_allowed
        if norm_blocked:
            filters["blocked_domains"] = norm_blocked

        if filters:
            web_search_tool["filters"] = filters

        if context_size:
            web_search_tool["search_context_size"] = context_size

        if country:
            country_code = str(country).strip().upper()
            if re.fullmatch(r"[A-Z]{2}", country_code):
                web_search_tool["user_location"] = {
                    "type": "approximate",
                    "country": country_code,
                }

        return web_search_tool

    def _convert_prompt_messages_to_responses_input(
        self, prompt_messages: list[PromptMessage]
    ) -> list[dict]:
        input_messages = []
        for message in prompt_messages:
            if isinstance(message, SystemPromptMessage):
                if isinstance(message.content, str):
                    input_messages.append({"role": "developer", "content": message.content})
                else:
                    parts = self._convert_multimodal_content_to_responses_parts(message.content)
                    if parts:
                        input_messages.append({"role": "developer", "content": parts})
            elif isinstance(message, UserPromptMessage):
                if isinstance(message.content, str):
                    input_messages.append({"role": "user", "content": message.content})
                else:
                    parts = self._convert_multimodal_content_to_responses_parts(message.content)
                    if parts:
                        input_messages.append({"role": "user", "content": parts})
            elif isinstance(message, AssistantPromptMessage):
                if message.tool_calls:
                    for tc in message.tool_calls:
                        input_messages.append(
                            {
                                "type": "function_call",
                                "call_id": tc.id,
                                "name": tc.function.name,
                                "arguments": tc.function.arguments,
                            }
                        )
                elif message.content:
                    input_messages.append({"role": "assistant", "content": message.content})
            elif isinstance(message, ToolPromptMessage):
                input_messages.append(
                    {
                        "type": "function_call_output",
                        "call_id": message.tool_call_id,
                        "output": message.content,
                    }
                )
        return input_messages

    @staticmethod
    def _convert_multimodal_content_to_responses_parts(
        content_items: Optional[list],
    ) -> list[dict[str, Any]]:
        content_parts: list[dict[str, Any]] = []
        for content_item in content_items or []:
            if content_item.type == PromptMessageContentType.TEXT:
                content_parts.append({"type": "input_text", "text": content_item.data})
            elif content_item.type == PromptMessageContentType.IMAGE:
                image_c: ImagePromptMessageContent = content_item
                image_part = {"type": "input_image"}
                if image_c.url:
                    image_part["image_url"] = image_c.url
                else:
                    image_part["image_url"] = image_c.data
                if image_c.detail:
                    image_part["detail"] = image_c.detail.value
                content_parts.append(image_part)
            elif content_item.type == PromptMessageContentType.VIDEO:
                # The Responses API has no dedicated video part. OpenAI-compatible
                # servers accept a video through an input_image part carrying a data
                # URI (the model extracts frames). The Chat Completions path uses the
                # video_url part instead, which the Responses API does not define.
                video_c: VideoPromptMessageContent = content_item
                video_part: dict[str, Any] = {"type": "input_image"}
                if video_c.url:
                    video_part["image_url"] = video_c.url
                else:
                    video_part["image_url"] = video_c.data
                content_parts.append(video_part)
            elif content_item.type == PromptMessageContentType.AUDIO:
                # The Responses API has no dedicated audio part. Send it as a file so
                # the attachment is not silently dropped; servers that support audio
                # can transcribe the payload from the data URI.
                audio_c: AudioPromptMessageContent = content_item
                audio_part: dict[str, Any] = {"type": "input_file"}
                if audio_c.url:
                    audio_part["file_url"] = audio_c.url
                else:
                    audio_part["filename"] = audio_c.filename or "audio"
                    audio_part["file_data"] = audio_c.data
                content_parts.append(audio_part)
            elif content_item.type == PromptMessageContentType.DOCUMENT:
                doc_c: DocumentPromptMessageContent = content_item
                file_part: dict[str, Any] = {"type": "input_file"}
                if doc_c.url:
                    file_part["file_url"] = doc_c.url
                elif doc_c.base64_data:
                    file_part["filename"] = doc_c.filename or "document"
                    file_part["file_data"] = f"data:{doc_c.mime_type};base64,{doc_c.base64_data}"
                if len(file_part) > 1:
                    content_parts.append(file_part)
        return content_parts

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
        client = self._create_openai_client(credentials)
        endpoint_model = credentials.get("endpoint_model_name") or model

        input_messages = self._convert_prompt_messages_to_responses_input(prompt_messages)

        responses_params: dict[str, Any] = {
            "model": endpoint_model,
            "input": input_messages,
        }

        if "temperature" in model_parameters:
            responses_params["temperature"] = model_parameters.get("temperature")
        if "top_p" in model_parameters:
            responses_params["top_p"] = model_parameters.get("top_p")
        if "max_tokens" in model_parameters:
            responses_params["max_output_tokens"] = model_parameters.pop("max_tokens")
        elif "max_completion_tokens" in model_parameters:
            responses_params["max_output_tokens"] = model_parameters.pop("max_completion_tokens")

        web_search_tool = self._extract_responses_web_search_config(model_parameters, credentials)
        response_tools = []

        if tools:
            for tool in tools:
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
                    "parameters": parameters,
                }
                response_tools.append(tool_dict)

        if web_search_tool:
            response_tools.append(web_search_tool)

        if response_tools:
            responses_params["tools"] = response_tools
            responses_params["tool_choice"] = "auto"

        if user and credentials.get("user_identity_support", "support") != "no_support":
            responses_params["safety_identifier"] = user

        if stop:
            responses_params["stop"] = stop

        response_format = model_parameters.get("response_format")
        if response_format:
            if response_format == "json_schema":
                json_schema_data = model_parameters.get("json_schema", {})
                if isinstance(json_schema_data, str):
                    try:
                        json_schema_data = json.loads(json_schema_data)
                    except json.JSONDecodeError:
                        json_schema_data = {}

                schema_name = json_schema_data.get("name", "response")
                raw_schema = json_schema_data.get("schema")
                if raw_schema is None or not isinstance(raw_schema, dict):
                    raw_schema = json_schema_data if isinstance(json_schema_data, dict) else {}

                adapted_schema = self._adapt_schema_for_structured_outputs(raw_schema)
                if (
                    credentials.get("structured_output_support") == "native_with_prompt"
                    and adapted_schema
                ):
                    prompt_messages = self._prepend_schema_prompt(
                        prompt_messages, json.dumps(adapted_schema, ensure_ascii=False)
                    )
                    responses_params["input"] = self._convert_prompt_messages_to_responses_input(
                        prompt_messages
                    )
                responses_params["text"] = {
                    "format": {
                        "type": "json_schema",
                        "name": schema_name,
                        "schema": adapted_schema,
                    }
                }
            else:
                responses_params["text"] = {"format": {"type": response_format}}

        reasoning_effort = model_parameters.get("reasoning_effort")
        if reasoning_effort:
            responses_params["reasoning"] = {"effort": reasoning_effort}

        response = client.responses.create(
            **responses_params,
            stream=stream,
        )

        if stream:
            return self._handle_responses_stream_response(
                model, credentials, response, prompt_messages, tools
            )
        else:
            return self._handle_responses_response(
                model, credentials, response, prompt_messages, tools
            )

    def _transform_invoke_error(self, error: Exception) -> InvokeError:
        # The SDK transforms errors raised before iteration, but not errors raised mid-stream.
        if isinstance(error, InvokeError):
            return error
        return super()._transform_invoke_error(error)

    @staticmethod
    def _require_completed_response(response: Any, event_type: str | None = None) -> None:
        status = getattr(response, "status", None)
        if (
            event_type in ("response.failed", "response.cancelled", "error")
            or status in ("failed", "cancelled")
            or getattr(response, "error", None)
        ):
            raise InvokeServerUnavailableError("Responses API request failed or was cancelled")
        if event_type == "response.incomplete" or status == "incomplete":
            reason = getattr(getattr(response, "incomplete_details", None), "reason", None)
            if reason not in ("max_output_tokens", "content_filter"):
                reason = "unknown"
            raise InvokeBadRequestError(f"Responses API output incomplete: {reason}")
        if status != "completed":
            raise InvokeConnectionError("Responses API did not return a completed response")

    def _responses_usage(
        self,
        model: str,
        credentials: dict,
        response: Any,
        prompt_messages: list[PromptMessage],
        content: str,
    ) -> LLMUsage:
        usage = getattr(response, "usage", None)
        # Gateways may use Chat Completions names or report just one count.
        prompt_tokens = getattr(usage, "input_tokens", None)
        if prompt_tokens is None:
            prompt_tokens = getattr(usage, "prompt_tokens", None)
        if prompt_tokens is None:
            prompt_tokens = self._num_tokens_from_messages(prompt_messages, credentials=credentials)
        completion_tokens = getattr(usage, "output_tokens", None)
        if completion_tokens is None:
            completion_tokens = getattr(usage, "completion_tokens", None)
        if completion_tokens is None:
            completion_tokens = self._num_tokens_from_string(content)
        return self._calc_response_usage(model, credentials, prompt_tokens, completion_tokens)

    @staticmethod
    def _responses_items(items: list[Any]) -> tuple[str, dict[str, tuple[int, Any]]]:
        """Keep each call's text position. Dify agents filter text after a tool call."""
        content = ""
        calls = {}
        for item in items:
            item_type = getattr(item, "type", "")
            status = getattr(item, "status", None)
            if item_type in ("message", "reasoning", "function_call") and status not in (
                None,
                "completed",
            ):
                raise InvokeBadRequestError("Responses API returned an incomplete output item")
            if item_type == "function_call":
                call_id = getattr(item, "call_id", None) or getattr(item, "id", None)
                if not call_id or not getattr(item, "name", None):
                    raise InvokeBadRequestError("Responses API returned an incomplete tool call")
                if call_id in calls:
                    _, previous = calls[call_id]
                    if previous.name != item.name or getattr(
                        previous, "arguments", None
                    ) != getattr(item, "arguments", None):
                        raise InvokeBadRequestError("Responses API returned conflicting tool calls")
                else:
                    calls[call_id] = (len(content), item)
            elif item_type == "reasoning":
                summary = "\n".join(
                    s.text
                    for s in (getattr(item, "summary", None) or [])
                    if getattr(s, "text", None)
                )
                if summary:
                    content += f"<think>\n{summary}\n</think>"
            elif item_type == "message":
                parts = getattr(item, "content", None) or []
                if isinstance(parts, str):
                    content += parts
                else:
                    for part in parts:
                        if getattr(part, "type", None) in ("output_text", "text", "input_text"):
                            content += getattr(part, "text", None) or ""
            elif item_type in ("output_text", "text"):
                content += getattr(item, "text", None) or ""
        return content, calls

    def _responses_output(
        self,
        response: Any,
        done_items: list[Any] | None = None,
        done_arguments: dict[str, str] | None = None,
    ) -> tuple[str, list[tuple[int, AssistantPromptMessage.ToolCall]]]:
        # Some gateways omit all or part of the output from the terminal response.
        streamed, previous = self._responses_items(done_items or [])
        output = getattr(response, "output", None) or []
        content, final = self._responses_items(output)
        content = content or streamed
        if not output and not content:
            for field in ("text", "content"):
                value = getattr(response, field, None)
                if isinstance(value, str) and value:
                    content = value
                    break

        calls = []
        items = final if previous.keys() <= final.keys() else previous | final
        for call_id, (position, item) in items.items():
            arguments = getattr(item, "arguments", None)
            if arguments in (None, "") and call_id in previous:
                _, prior = previous[call_id]
                arguments = getattr(prior, "arguments", None)
            if arguments in (None, "") and done_arguments:
                arguments = done_arguments.get(getattr(item, "id", None))
            if arguments in (None, ""):
                raise InvokeBadRequestError("Responses API returned an incomplete tool call")
            call = AssistantPromptMessage.ToolCall(
                id=call_id,
                type="function",
                function=AssistantPromptMessage.ToolCall.ToolCallFunction(
                    name=item.name,
                    arguments=arguments if isinstance(arguments, str) else json.dumps(arguments),
                ),
            )
            calls.append((position, call))
        return content, sorted(calls, key=lambda entry: entry[0])

    def _handle_responses_response(
        self,
        model: str,
        credentials: dict,
        response: Any,
        prompt_messages: list[PromptMessage],
        tools: Optional[list[PromptMessageTool]] = None,
    ) -> LLMResult:
        self._require_completed_response(response)
        content, calls = self._responses_output(response)
        return LLMResult(
            model=model,
            message=AssistantPromptMessage(content=content, tool_calls=[call for _, call in calls]),
            usage=self._responses_usage(model, credentials, response, prompt_messages, content),
        )

    def _handle_responses_stream_response(
        self,
        model: str,
        credentials: dict,
        response: Any,
        prompt_messages: list[PromptMessage],
        tools: Optional[list[PromptMessageTool]] = None,
    ) -> Generator:
        full_text = ""
        emitted = 0
        index = 0
        is_reasoning = False
        done_items = []
        defer_text = False
        done_arguments = {}
        summary_index = 0

        try:
            for chunk in response:
                event = getattr(chunk, "type", "")
                if event in (
                    "response.completed",
                    "response.incomplete",
                    "response.failed",
                    "response.cancelled",
                    "error",
                ):
                    terminal = getattr(chunk, "response", None)
                    self._require_completed_response(terminal, event)
                    break

                if event == "response.function_call_arguments.done":
                    done_arguments[chunk.item_id] = chunk.arguments
                    continue
                if event == "response.output_item.done":
                    done_items.append(chunk.item)
                    if getattr(chunk.item, "type", None) == "function_call":
                        defer_text = True
                    continue

                delta = getattr(chunk, "delta", None)
                if not delta:
                    continue
                if event == "response.reasoning_summary_text.delta":
                    current = getattr(chunk, "summary_index", 0)
                    if is_reasoning and current != summary_index:
                        delta = "\n" + delta
                    summary_index = current
                    part = {"reasoning": delta}
                elif event == "response.output_text.delta":
                    part = {"content": delta}
                elif getattr(delta, "text", None):
                    part = {"content": delta.text}
                else:
                    continue

                piece, is_reasoning = self._wrap_thinking_by_reasoning_content(part, is_reasoning)
                full_text += piece
                # Dify agents treat text after a tool call differently. Keep it behind the call.
                if not piece or defer_text:
                    continue
                yield LLMResultChunk(
                    model=model,
                    delta=LLMResultChunkDelta(
                        index=index, message=AssistantPromptMessage(content=piece)
                    ),
                )
                emitted += len(piece)
                index += 1
            else:
                raise InvokeConnectionError("Responses API stream ended without a terminal event")
        except APIConnectionError as exc:
            raise InvokeConnectionError("Responses API stream interrupted") from exc
        except APIError as exc:
            raise InvokeServerUnavailableError("Responses API stream failed") from exc
        finally:
            close = getattr(response, "close", None)
            if callable(close):
                close()

        content, calls = self._responses_output(terminal, done_items, done_arguments)
        # Only append a missing suffix when the terminal text agrees with the streamed prefix.
        matches = content.startswith(full_text)
        if matches:
            full_text = content
        elif is_reasoning:
            full_text += "\n</think>"

        usage = self._responses_usage(model, credentials, terminal, prompt_messages, full_text)
        for position, call in calls:
            if matches and position > emitted:
                yield LLMResultChunk(
                    model=model,
                    delta=LLMResultChunkDelta(
                        index=index,
                        message=AssistantPromptMessage(content=full_text[emitted:position]),
                    ),
                )
                emitted = position
                index += 1
            yield LLMResultChunk(
                model=model,
                delta=LLMResultChunkDelta(
                    index=index, message=AssistantPromptMessage(content="", tool_calls=[call])
                ),
            )
            index += 1

        yield LLMResultChunk(
            model=model,
            delta=LLMResultChunkDelta(
                index=index,
                message=AssistantPromptMessage(content=full_text[emitted:]),
                finish_reason="stop",
                usage=usage,
            ),
        )
