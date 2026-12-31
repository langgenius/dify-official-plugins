from typing import Any, Generator
import requests
from dify_plugin.entities.tool import ToolInvokeMessage
from dify_plugin import Tool

SERPER_API_URL = "https://google.serper.dev/search"


class SerperSearchTool(Tool):
    def _parse_response(self, response: dict) -> dict:
        result = {}
        graph = response.get("knowledgeGraph")
        if isinstance(graph, dict):
            result["title"] = graph.get("title", "")
            result["description"] = graph.get("description", "")
        organic = response.get("organic")
        if isinstance(organic, list):
            result["organic"] = [
                {
                    "title": item.get("title", ""),
                    "link": item.get("link", ""),
                    "snippet": item.get("snippet", ""),
                }
                for item in organic
                if isinstance(item, dict)
            ]
        return result

    def _invoke(
        self, tool_parameters: dict[str, Any]
    ) -> Generator[ToolInvokeMessage, None, None]:
        serperapi_api_key = self.runtime.credentials.get("serperapi_api_key")
        if not serperapi_api_key:
            yield self.create_text_message("Serper.dev API key is required.")
            return

        query = tool_parameters.get("query")
        if not isinstance(query, str) or not query.strip():
            yield self.create_text_message("Please input a search query")
            return

        base_url = self.runtime.credentials.get("base_url")
        if not base_url:
            base_url = SERPER_API_URL

        params = {"q": query, "gl": "us", "hl": "en"}
        headers = {"X-API-KEY": serperapi_api_key, "Content-Type": "application/json"}
        try:
            response = requests.get(
                url=base_url, params=params, headers=headers, timeout=10
            )
            response.raise_for_status()
            valuable_res = self._parse_response(response.json())
        except requests.exceptions.RequestException as exc:
            yield self.create_text_message(
                f"An error occurred while invoking the tool: {exc}."
            )
            return
        yield self.create_json_message(valuable_res)
