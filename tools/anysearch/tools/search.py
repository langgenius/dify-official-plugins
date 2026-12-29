from collections.abc import Generator
from typing import Any

from dify_plugin import Tool
from dify_plugin.entities.tool import ToolInvokeMessage

from tools._client import AnySearchClient
from tools._models import SearchRequest, VerticalSearchRequest
from tools._output import messages


class SearchTool(Tool):
    request_model = SearchRequest

    def _invoke(self, tool_parameters: dict[str, Any]) -> Generator[ToolInvokeMessage, None, None]:
        request = self.request_model.model_validate(tool_parameters)
        request_id, data = AnySearchClient(self.runtime.credentials).search(request)
        results = []
        for item in data.results[: request.max_results]:
            result = item.model_dump(mode="json", exclude_unset=True)
            result["content"] = item.content or item.snippet or ""
            results.append(result)

        payload = {
            "request_id": request_id,
            "query": request.query,
            "tag": request.tag if isinstance(request, VerticalSearchRequest) else "",
            "results": results,
            "result_count": len(results),
            "metadata": data.metadata.model_dump(),
        }
        text = "\n\n".join(
            f"{index}. {item['title']}\n{item['url']}\n{item['content']}"
            for index, item in enumerate(results, start=1)
        )
        yield from messages(self, payload, text or "No results found.")
