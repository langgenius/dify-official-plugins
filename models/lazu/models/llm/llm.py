from collections.abc import Generator

import requests
from dify_plugin import OAICompatLargeLanguageModel
from dify_plugin.entities.model import ModelFeature
from dify_plugin.entities.model.llm import LLMMode, LLMResult, LLMResultChunk
from dify_plugin.entities.model.message import (
    AssistantPromptMessage,
    PromptMessage,
    PromptMessageTool,
)
from dify_plugin.errors.model import InvokeError

from models._credentials import normalize_endpoint_url, validate_model_access


class LazuLargeLanguageModel(OAICompatLargeLanguageModel):
    """OpenAI-compatible chat models served by Lazu."""

    def _resolved_credentials(self, model: str, credentials: dict) -> dict:
        resolved = {
            **credentials,
            "endpoint_url": normalize_endpoint_url(credentials.get("endpoint_url")),
            "mode": credentials.get("mode") or "chat",
        }
        if "function_calling_type" not in resolved:
            schema = self.get_model_schema(model, resolved)
            if schema and {ModelFeature.TOOL_CALL, ModelFeature.MULTI_TOOL_CALL} & set(
                schema.features or []
            ):
                resolved["function_calling_type"] = "tool_call"
        return resolved

    def validate_credentials(self, model: str, credentials: dict) -> None:
        validate_model_access(credentials, model)

    def _invoke(
        self,
        model: str,
        credentials: dict,
        prompt_messages: list[PromptMessage],
        model_parameters: dict,
        tools: list[PromptMessageTool] | None = None,
        stop: list[str] | None = None,
        stream: bool = True,
        user: str | None = None,
    ) -> LLMResult | Generator[LLMResultChunk, None, None]:
        return super()._invoke(
            model=model,
            credentials=self._resolved_credentials(model, credentials),
            prompt_messages=prompt_messages,
            model_parameters=model_parameters,
            tools=tools,
            stop=stop,
            stream=stream,
            user=user,
        )

    def get_num_tokens(
        self,
        model: str,
        credentials: dict,
        prompt_messages: list[PromptMessage],
        tools: list[PromptMessageTool] | None = None,
    ) -> int:
        return super().get_num_tokens(
            model,
            self._resolved_credentials(model, credentials),
            prompt_messages,
            tools,
        )

    def _handle_generate_response(
        self,
        model: str,
        credentials: dict,
        response: requests.Response,
        prompt_messages: list[PromptMessage],
    ) -> LLMResult:
        response_json: dict = response.json()

        choices = response_json.get("choices")
        if not choices:
            raise InvokeError("Lazu returned a response without choices")
        output = choices[0]

        completion_type = LLMMode.value_of(credentials.get("mode") or "chat")
        function_calling_type = credentials.get("function_calling_type", "no_call")

        content = ""
        tool_calls = None
        if completion_type is LLMMode.CHAT:
            message = output.get("message") or {}
            content = message.get("content")
            if function_calling_type == "tool_call":
                tool_calls = message.get("tool_calls")
            elif function_calling_type == "function_call":
                tool_calls = message.get("function_call")
        else:
            content = output.get("text")
        if not isinstance(content, str):
            content = ""

        assistant_message = AssistantPromptMessage(content=content, tool_calls=[])
        if tool_calls:
            if function_calling_type == "tool_call":
                assistant_message.tool_calls = self._extract_response_tool_calls(tool_calls)
            else:
                function_call = self._extract_response_function_call(tool_calls)
                assistant_message.tool_calls = [function_call] if function_call else []

        usage = response_json.get("usage") or {}
        prompt_tokens = usage.get("prompt_tokens")
        if prompt_tokens is None:
            prompt_tokens = self._num_tokens_from_messages(prompt_messages, credentials=credentials)
        completion_tokens = usage.get("completion_tokens")
        if completion_tokens is None:
            completion_tokens = self._num_tokens_from_string(content)

        return LLMResult(
            id=response_json.get("id"),
            model=response_json.get("model", model),
            message=assistant_message,
            usage=self._calc_response_usage(model, credentials, prompt_tokens, completion_tokens),
        )
