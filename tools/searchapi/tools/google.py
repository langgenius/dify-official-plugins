from __future__ import annotations

from typing import Any, Generator
import re
import requests
from dify_plugin.entities.tool import ToolInvokeMessage
from dify_plugin import Tool

SEARCH_API_URL = "https://www.searchapi.io/api/v1/search"

# BCP-47-ish language code (e.g. "en", "zh-cn", "bem"). SearchAPI rejects
# malformed values with a 422; we guard early to avoid the round trip.
_HL_RE = re.compile(r"^[A-Za-z][A-Za-z-]{1,15}$")
# Country / region code (e.g. "us", "de"). Same shape guard as hl.
_GL_RE = re.compile(r"^[A-Za-z][A-Za-z-]{1,15}$")


class SearchAPI:
    """
    SearchAPI tool provider.
    """

    def __init__(self, api_key: str) -> None:
        """Initialize SearchAPI tool provider."""
        self.searchapi_api_key = api_key

    def run(self, query: str, **kwargs: Any) -> str:
        """Run query through SearchAPI and parse result."""
        type = kwargs.get("result_type", "text")
        return self._process_response(self.results(query, **kwargs), type=type)

    def results(self, query: str, **kwargs: Any) -> dict:
        """Run query through SearchAPI and return the raw result."""
        params = self.get_params(query, **kwargs)
        response = requests.get(
            url=SEARCH_API_URL,
            params=params,
            headers={"Authorization": f"Bearer {self.searchapi_api_key}"},
            timeout=10,
        )
        response.raise_for_status()
        return response.json()

    def get_params(self, query: str, **kwargs: Any) -> dict[str, str]:
        """Get parameters for SearchAPI."""
        return {
            "engine": "google",
            "q": query,
            **{
                key: value for (key, value) in kwargs.items() if value not in {None, ""}
            },
        }

    @staticmethod
    def _process_response(res: dict, type: str) -> str:
        """Process response from SearchAPI."""
        if "error" in res:
            return res["error"]
        toret = ""
        if type == "text":
            if "answer_box" in res and "answer" in res["answer_box"]:
                toret += res["answer_box"]["answer"] + "\n"
            if "answer_box" in res and "snippet" in res["answer_box"]:
                toret += res["answer_box"]["snippet"] + "\n"
            if "knowledge_graph" in res and "description" in res["knowledge_graph"]:
                toret += res["knowledge_graph"]["description"] + "\n"
            if res.get("organic_results") and "snippet" in res["organic_results"][0]:
                for item in res["organic_results"]:
                    toret += (
                        "content: "
                        + item["snippet"]
                        + "\n"
                        + "link: "
                        + item["link"]
                        + "\n"
                    )
            if toret == "":
                toret = "No good search result found"
        elif type == "link":
            answer_box = res.get("answer_box") or {}
            answer_result = (
                answer_box.get("organic_result")
                if isinstance(answer_box, dict)
                else None
            )

            if (
                isinstance(answer_result, dict)
                and answer_result.get("title")
                and answer_result.get("link")
            ):
                toret = (
                    f"[{answer_result['title']}]"
                    f"({answer_result['link']})\n"
                )
            else:
                for result_key in (
                    "organic_results",
                    "related_questions",
                    "related_searches",
                ):
                    items = res.get(result_key) or []
                    if not isinstance(items, list):
                        continue

                    links = []
                    for item in items:
                        if not isinstance(item, dict):
                            continue

                        title = item.get("title")
                        link = item.get("link")

                        if (
                            isinstance(title, str)
                            and title.strip()
                            and isinstance(link, str)
                            and link.strip()
                        ):
                            links.append(f"[{title}]({link})")

                    if links:
                        toret = "\n".join(links) + "\n"
                        break

                if not toret:
                    toret = "No good search result found"

        return toret


class GoogleTool(Tool):
    def _invoke(
        self, tool_parameters: dict[str, Any]
    ) -> Generator[ToolInvokeMessage, None, None]:
        """
        Invoke the SearchApi tool.
        """
        api_key = self.runtime.credentials.get("searchapi_api_key")
        if not api_key:
            yield self.create_text_message("SearchAPI API key is required.")
            return

        gl = tool_parameters.get("gl", "us")
        hl = tool_parameters.get("hl", "en")
        if not _GL_RE.match(gl or ""):
            yield self.create_text_message(
                f"Invalid 'gl' parameter: {gl!r}. Expected a language or country code (e.g. 'us')."
            )
            return
        if not _HL_RE.match(hl or ""):
            yield self.create_text_message(
                f"Invalid 'hl' parameter: {hl!r}. Expected a language code (e.g. 'en', 'zh-cn')."
            )
            return

        query = tool_parameters["query"]
        result_type = tool_parameters["result_type"]
        num = tool_parameters.get("num", 10)
        google_domain = tool_parameters.get("google_domain", "google.com")
        location = tool_parameters.get("location")
        try:
            result = SearchAPI(api_key).run(
                query,
                result_type=result_type,
                num=num,
                google_domain=google_domain,
                gl=gl,
                hl=hl,
                location=location,
            )
        except requests.exceptions.RequestException as exc:
            yield self.create_text_message(
                f"An error occurred while invoking the tool: {exc}."
            )
            return
        if result_type == "text":
            yield self.create_text_message(text=result)
        yield self.create_link_message(link=result)
