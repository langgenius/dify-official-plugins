from collections.abc import Generator
from typing import Optional, Union
from dify_plugin import OAICompatLargeLanguageModel
from dify_plugin.entities.model import AIModelEntity, ModelFeature
from dify_plugin.entities.model.llm import LLMResult
import re
from dify_plugin.entities.model.message import (
    AssistantPromptMessage,
    PromptMessage,
    PromptMessageTool,
)


class HuaweiCloudMaasLargeLanguageModel(OAICompatLargeLanguageModel):
    _BASE_URL_V2 = "https://api.modelarts-maas.com/v2"
    _THINKING_PATH_XDS = "thinking.type.enabled"
    _THINKING_PATH_VLLM = "chat_template_kwargs.enable_thinking.true"
    _THINK_PATTERN = re.compile(r"<think>(.*?)</think>", re.DOTALL | re.IGNORECASE)

    # The public v2 Chat API uses a boolean inside chat_template_kwargs.
    _V2_THINKING_MODELS = frozenset(
        {"openpangu-2.1-pro", "glm-5.2", "glm-5.2-arkts-spark", "deepseek-v4.1-flash-1017"}
    )

    # Custom deployments can still use IDs retired from the public preset catalog.
    thinking_mapping = {
        "qwen3-32b": _THINKING_PATH_VLLM,
        "qwen3-30b-a3b": _THINKING_PATH_VLLM,
        "glm-5.1": _THINKING_PATH_XDS,
        "glm-5.2": _THINKING_PATH_XDS,
        "glm-5.2-arkts-spark": _THINKING_PATH_XDS,
        "glm-5.3": _THINKING_PATH_XDS,
        "kimi-k2.6": _THINKING_PATH_XDS,
        "deepseek-v4-flash": _THINKING_PATH_XDS,
        "deepseek-v4.1-flash": _THINKING_PATH_XDS,
        "deepseek-v4.1-flash-1017": _THINKING_PATH_XDS,
        "openpangu-2.0-flash": _THINKING_PATH_XDS,
        "openpangu-2.0-pro": _THINKING_PATH_XDS,
    }

    # Models whose thinking is always on (thinking.type=disabled is rejected/ignored)
    # and whose depth is tuned via top-level ``reasoning_effort`` instead.
    _ALWAYS_THINKING_MODELS = frozenset({"glm-5.3", "glm-5.4"})
    _REASONING_EFFORT_OPTIONS = frozenset({"low", "high", "max"})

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
        self._add_custom_parameters(model, credentials)
        self._add_function_call(model, credentials)

        enable_thinking = model_parameters.pop("enable_thinking", None)
        if model in self._ALWAYS_THINKING_MODELS:
            self._apply_reasoning_effort(model_parameters)
        elif (
            enable_thinking is not None
            and model in self._V2_THINKING_MODELS
            and credentials["endpoint_url"].rstrip("/") == self._BASE_URL_V2
        ):
            model_parameters.setdefault("chat_template_kwargs", {})["thinking"] = bool(
                enable_thinking
            )
        elif enable_thinking is not None:
            path = HuaweiCloudMaasLargeLanguageModel.thinking_mapping.get(
                model, HuaweiCloudMaasLargeLanguageModel._THINKING_PATH_XDS
            ).split(".")
            if bool(enable_thinking) and path[2] == "enabled":
                value = "enabled"
            elif not bool(enable_thinking) and path[2] == "enabled":
                value = "disabled"
            else:
                value = bool(enable_thinking)
            model_parameters[path[0]] = {path[1]: value}

        # DeepSeek models require reasoning content split in the tool use context
        if model.lower().startswith("deepseek"):
            self.insert_cot_tool_call(prompt_messages)

        return super()._invoke(
            model, credentials, prompt_messages, model_parameters, tools, stop, stream
        )

    def _apply_reasoning_effort(self, model_parameters: dict) -> None:
        # Never send thinking.type=disabled; an old saved enable_thinking=False is dropped above.
        model_parameters["thinking"] = {"type": "enabled"}
        reasoning_effort = model_parameters.pop("reasoning_effort", None)
        if reasoning_effort is None or reasoning_effort == "":
            return  # let the server use its default effort
        reasoning_effort = str(reasoning_effort).strip().lower()
        if reasoning_effort not in self._REASONING_EFFORT_OPTIONS:
            raise ValueError(
                f"Invalid reasoning_effort '{reasoning_effort}', "
                f"expected one of: {', '.join(sorted(self._REASONING_EFFORT_OPTIONS))}"
            )
        model_parameters["reasoning_effort"] = reasoning_effort

    def validate_credentials(self, model: str, credentials: dict) -> None:
        self._add_custom_parameters(model, credentials)
        super().validate_credentials(model, credentials)

    def _add_custom_parameters(self, model: str, credentials: dict) -> None:
        credentials["mode"] = "chat"
        credentials["endpoint_url"] = str(credentials.get("maas_base_url", self._BASE_URL_V2))

    def _add_function_call(self, model: str, credentials: dict) -> None:
        model_schema = self.get_model_schema(model, credentials)
        if model_schema and {
            ModelFeature.TOOL_CALL,
            ModelFeature.MULTI_TOOL_CALL,
        }.intersection(model_schema.features or []):
            credentials["function_calling_type"] = "tool_call"

    def get_customizable_model_schema(
        self, model: str, credentials: dict
    ) -> Optional[AIModelEntity]:
        entity = super().get_customizable_model_schema(model, credentials)

        return entity

    def insert_cot_tool_call(self, messages: list[PromptMessage]) -> None:
        for message in messages:
            if isinstance(message, AssistantPromptMessage) and message.tool_calls:
                content, reasoning_content = (
                    HuaweiCloudMaasLargeLanguageModel._extract_reasoning_content(message.content)
                )
                message.content = content
                opaque_body = message.opaque_body if isinstance(message.opaque_body, dict) else {}
                message.opaque_body = {
                    **opaque_body,
                    "reasoning_content": reasoning_content,
                }

    @staticmethod
    def _extract_reasoning_content(text: str) -> tuple[str, Optional[str]]:
        if not text:
            return text, None

        # Find all <think>...</think> blocks
        matches = HuaweiCloudMaasLargeLanguageModel._THINK_PATTERN.findall(text)
        reasoning_content = "\n".join(match.strip() for match in matches) if matches else None

        # Remove all <think>...</think> blocks from original text
        clean_text = HuaweiCloudMaasLargeLanguageModel._THINK_PATTERN.sub("", text)

        # Clean up extra whitespace
        clean_text = re.sub(r"\n\s*\n", "\n\n", clean_text).strip()

        return clean_text, reasoning_content

    def _convert_prompt_message_to_dict(
        self, message: PromptMessage, credentials: dict | None = None
    ) -> dict:
        message_dict = super()._convert_prompt_message_to_dict(message, credentials)
        if isinstance(message, AssistantPromptMessage) and message.opaque_body:
            message_dict["reasoning_content"] = message.opaque_body.get("reasoning_content")
        return message_dict
