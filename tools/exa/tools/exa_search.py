from collections.abc import Generator
from typing import Any

from dify_plugin import Tool
from dify_plugin.entities.tool import ToolInvokeMessage
from tools._client import content_options, integer, post, query_payload, split_list
from tools._output import format_results

SEARCH_TYPES = ("auto", "fast", "instant", "lite", "deep-lite", "deep", "deep-reasoning")
CATEGORIES = ("company", "publication", "news", "personal site", "financial report", "people")


class ExaSearchTool(Tool):
    def _invoke(self, tool_parameters: dict[str, Any]) -> Generator[ToolInvokeMessage, None, None]:
        params = tool_parameters
        payload = query_payload(params)
        mode = params.get("search_type") or "auto"
        category = params.get("category")
        if mode not in SEARCH_TYPES:
            raise ValueError(f"Choose a search_type from {', '.join(SEARCH_TYPES)}.")
        if category and category not in CATEGORIES:
            raise ValueError(f"Choose a category from {', '.join(CATEGORIES)}.")
        contents = content_options(params, search=True)
        if mode == "lite" and ("maxAgeHours" in contents or "summary" in contents):
            raise ValueError("lite does not support max_age_hours or summary. Use auto instead.")

        payload.update({
            "type": mode,
            "numResults": integer(params.get("num_results", 10), "num_results", 1, 100),
            "moderation": params.get("moderation", False),
            "contents": contents,
        })
        if category:
            payload["category"] = category
        for name, field in (("include_domains", "includeDomains"), ("exclude_domains", "excludeDomains")):
            domains = split_list(params.get(name))
            if domains:
                payload[field] = domains
        if category == "people" and "excludeDomains" in payload:
            raise ValueError("The people category does not support exclude_domains.")
        for name, field in (
            ("start_published_date", "startPublishedDate"),
            ("end_published_date", "endPublishedDate"),
        ):
            date = (params.get(name) or "").strip()
            if date:
                if category in ("company", "people"):
                    raise ValueError(f"The {category} category does not support {name}.")
                payload[field] = date

        data = post(self.runtime.credentials, "/search", payload)
        yield self.create_json_message(data)
        yield self.create_text_message(format_results(data))
