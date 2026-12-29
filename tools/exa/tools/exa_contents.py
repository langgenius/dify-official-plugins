from collections.abc import Generator
from typing import Any

from dify_plugin import Tool
from dify_plugin.entities.tool import ToolInvokeMessage
from tools._client import content_options, integer, post, split_list
from tools._output import format_results


class ExaContentsTool(Tool):
    def _invoke(self, tool_parameters: dict[str, Any]) -> Generator[ToolInvokeMessage, None, None]:
        params = tool_parameters
        urls = split_list(params.get("urls"))
        if not 1 <= len(urls) <= 100:
            raise ValueError("Provide between 1 and 100 URLs separated by commas or newlines.")
        payload = content_options(params, search=False)
        payload["urls"] = urls
        timeout = params.get("livecrawl_timeout")
        if timeout not in (None, ""):
            payload["livecrawlTimeout"] = integer(timeout, "livecrawl_timeout", 1, 90000)
        subpages = integer(params.get("subpages", 0), "subpages", 0, 100)
        if subpages:
            payload["subpages"] = subpages
        targets = split_list(params.get("subpage_target"))
        if targets:
            payload["subpageTarget"] = targets[0] if len(targets) == 1 else targets

        data = post(self.runtime.credentials, "/contents", payload)
        yield self.create_json_message(data)
        yield self.create_text_message(format_results(data))
