"""DeepSeek reasoning and server tool metadata shared by both transports."""

from html import escape

from dify_plugin.entities.model.llm import LLMResult

THINK_MARKER = "<!--dify-deepseek-reasoning-->"


class StreamMetadata:
    def __init__(self) -> None:
        self.metadata: dict = {}
        self.reasoning = ""

    def observe(self, chunk: dict) -> None:
        for choice in chunk.get("choices") or []:
            delta = choice.get("delta") or {}
            self.reasoning += delta.get("reasoning_content") or ""
            event = choice.get("server_tool_event") or {}
            if event.get("type") == "step_reasoning_done":
                self.reasoning = ""
            for field in ("server_tool_calls", "annotations", "title", "refusal"):
                if field in delta:
                    self.metadata[field] = delta[field]
            if (
                choice.get("finish_reason") is not None
                and "server_tool_calls" in self.metadata
            ):
                # Earlier reasoning belongs to the steps in server_tool_calls.
                self.metadata["reasoning_content"] = self.reasoning
        usage = chunk.get("usage")
        if isinstance(usage, dict) and "server_tool_use" in usage:
            self.metadata["server_tool_use"] = usage["server_tool_use"]


def apply_response_metadata(result: LLMResult, data: dict) -> LLMResult:
    response_message = data["choices"][0].get("message", {})
    metadata = {
        field: response_message[field]
        for field in ("server_tool_calls", "annotations", "title", "refusal")
        if field in response_message
    }
    usage = data.get("usage") or {}
    if "server_tool_use" in usage:
        metadata["server_tool_use"] = usage["server_tool_use"]
    if metadata:
        result.message.opaque_body = {
            **(result.message.opaque_body or {}),
            **metadata,
        }
    reasoning_content = response_message.get("reasoning_content")
    if not isinstance(reasoning_content, str):
        return result

    opaque_body = (
        result.message.opaque_body
        if isinstance(result.message.opaque_body, dict)
        else {}
    )
    result.message.opaque_body = {
        **opaque_body,
        "reasoning_content": reasoning_content,
    }
    if reasoning_content:
        result.message.content = (
            f"<think>\n{THINK_MARKER}"
            f"{escape(reasoning_content, quote=False)}\n</think>"
            f"{result.message.content or ''}"
        )
    return result
