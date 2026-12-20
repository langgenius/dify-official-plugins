from collections.abc import Generator
from typing import Any

from dify_plugin import Tool
from dify_plugin.entities.tool import ToolInvokeMessage
from tools._client import post, query_payload
from tools._output import format_pages

MODELS = ("exa", "exa-pro", "exa-research", "exa-fast")


class ExaAnswerTool(Tool):
    def _invoke(self, tool_parameters: dict[str, Any]) -> Generator[ToolInvokeMessage, None, None]:
        params = tool_parameters
        payload = query_payload(params)
        model = params.get("model") or "exa"
        if model not in MODELS:
            raise ValueError(f"Choose a model from {', '.join(MODELS)}.")
        payload.update({
            "model": model,
            "text": params.get("text", False),
            "stream": False,
        })
        prompt = (params.get("system_prompt") or "").strip()
        if prompt:
            payload["systemPrompt"] = prompt

        data = post(self.runtime.credentials, "/answer", payload)
        answer = data.get("answer") or "No answer returned."
        citations = format_pages(data.get("citations") or [])
        if citations:
            answer += f"\n\n## Citations\n\n{citations}"
        yield self.create_json_message(data)
        yield self.create_text_message(answer)
