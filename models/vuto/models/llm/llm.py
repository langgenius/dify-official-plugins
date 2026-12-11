from collections.abc import Generator

from dify_plugin import OAICompatLargeLanguageModel
from dify_plugin.entities.model.llm import LLMMode, LLMResult
from dify_plugin.entities.model.message import PromptMessage, PromptMessageTool

DEFAULT_ENDPOINT_URL = "https://vuto.ai/v2"


class VutoLargeLanguageModel(OAICompatLargeLanguageModel):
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
    ) -> LLMResult | Generator:
        self._add_custom_parameters(credentials)
        return super()._invoke(
            model,
            credentials,
            prompt_messages,
            model_parameters,
            tools,
            stop,
            stream,
            user,
        )

    def validate_credentials(self, model: str, credentials: dict) -> None:
        self._add_custom_parameters(credentials)
        super().validate_credentials(model, credentials)

    @staticmethod
    def _add_custom_parameters(credentials: dict) -> None:
        credentials["endpoint_url"] = normalize_endpoint_url(
            credentials.get("endpoint_url")
        )
        credentials["mode"] = LLMMode.CHAT.value
        credentials["function_calling_type"] = "tool_call"
        credentials["stream_function_calling"] = "supported"
        credentials["vision_support"] = "support"


def normalize_endpoint_url(endpoint_url: str | None) -> str:
    """Return the API root without a trailing slash.

    `OAICompatLargeLanguageModel` joins `chat/completions` onto the base URL, so
    `https://vuto.ai/v2` becomes `https://vuto.ai/v2/chat/completions`. A pasted
    `.../v2/chat/completions` is trimmed back to the root, and a bare host gets
    the `/v2` prefix.
    """
    url = (endpoint_url or "").strip().rstrip("/")
    if not url:
        return DEFAULT_ENDPOINT_URL
    for suffix in ("/chat/completions", "/completions"):
        if url.endswith(suffix):
            url = url[: -len(suffix)]
            break
    if "://" not in url:
        url = f"https://{url}"
    root, _, path = url.partition("://")
    host, _, rest = path.partition("/")
    if not host:
        return DEFAULT_ENDPOINT_URL
    if not rest:
        return f"{root}://{host}/v2"
    return f"{root}://{host}/{rest}"
