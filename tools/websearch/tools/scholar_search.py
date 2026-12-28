from typing import Any, Generator
from urllib.parse import urlencode
import requests
from dify_plugin.entities.tool import ToolInvokeMessage
from dify_plugin import Tool

BASE_URL = "https://api.serply.io/v1/scholar/"


class SerplyApi:
    """
    SerplyApi tool provider.
    """

    def __init__(self, api_key: str) -> None:
        """Initialize SerplyApi tool provider."""
        self.serply_api_key = api_key

    def run(self, query: str, **kwargs: Any) -> str:
        """Run query through SerplyApi and parse result."""
        params = {"q": query, "hl": kwargs.get("hl", "en"), "gl": kwargs.get("gl", "US"), "num": kwargs.get("num", 10)}
        location = kwargs.get("location", "US")
        headers = {
            "X-API-KEY": self.serply_api_key,
            "X-User-Agent": kwargs.get("device", "desktop"),
            "X-Proxy-Location": location,
            "User-Agent": "Dify",
        }
        url = f"{BASE_URL}{urlencode(params)}"
        res = requests.get(url, headers=headers)
        res = res.json()
        return self.parse_results(res)

    @staticmethod
    def parse_results(res: dict) -> str:
        """Process response from Serply Scholar Search."""
        articles = res.get("articles", [])
        if not articles:
            raise ValueError(f"Got error from Serply: {res}")
        records = []
        for article in articles:
            title = article.get("title")
            link = (article.get("doc") or {}).get("link") or article.get("link")
            if not title or not link:
                continue

            lines = [f"Title: {title}", f"Link: {link}"]
            if article.get("description"):
                lines.append(f"Description: {article['description']}")
            if article.get("cite") is not None:
                lines.append(f"Cite: {article['cite']}")
            authors = (article.get("author") or {}).get("authors") or []
            names = [a["name"] for a in authors if isinstance(a, dict) and a.get("name")]
            if names:
                lines.append(f"Authors: {', '.join(names)}")
            lines.append("---")
            records.append("\n".join(lines))
        content = "\n".join(records)
        return f"\nScholar results:\n {content}\n"


class ScholarSearchTool(Tool):
    def _invoke(
        self, tool_parameters: dict[str, Any]
    ) -> Generator[ToolInvokeMessage, None, None]:
        """
        Invoke the SerplyApi tool.
        """
        query = tool_parameters["query"]
        gl = tool_parameters.get("gl", "us")
        hl = tool_parameters.get("hl", "en")
        location = tool_parameters.get("location")
        api_key = self.runtime.credentials["serply_api_key"]
        result = SerplyApi(api_key).run(query, gl=gl, hl=hl, location=location)
        yield self.create_text_message(text=result)
