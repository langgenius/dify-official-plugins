from collections.abc import Generator
from typing import Any

from dify_plugin import Tool
from dify_plugin.entities.tool import ToolInvokeMessage

from tools._client import AnySearchClient
from tools._models import ExtractRequest
from tools._output import messages


class ExtractTool(Tool):
    def _invoke(self, tool_parameters: dict[str, Any]) -> Generator[ToolInvokeMessage, None, None]:
        request = ExtractRequest.model_validate(tool_parameters)
        request_id, data = AnySearchClient(self.runtime.credentials).extract(request)
        content = data.content[: request.max_chars]
        payload = {
            "request_id": request_id,
            "url": str(data.url),
            "title": data.title,
            "content": content,
            "received_length": len(data.content),
            "content_length": len(content),
            "truncated": len(content) < len(data.content),
        }
        yield from messages(self, payload, content)
