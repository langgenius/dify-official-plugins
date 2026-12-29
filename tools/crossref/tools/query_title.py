import time
from collections.abc import Generator
from typing import Any

import requests
from dify_plugin import Tool
from dify_plugin.entities.tool import ToolInvokeMessage


def convert_time_str_to_seconds(time_str: str) -> int:
    """
    Convert a time string to seconds.
    example: 1s -> 1,  1m30s -> 90, 1h30m -> 5400, 1h30m30s -> 5430
    """
    time_str = time_str.lower().strip().replace(" ", "")
    seconds = 0
    if "h" in time_str:
        (hours, time_str) = time_str.split("h")
        seconds += int(hours) * 3600
    if "m" in time_str:
        (minutes, time_str) = time_str.split("m")
        seconds += int(minutes) * 60
    if "s" in time_str:
        seconds += int(time_str.replace("s", ""))
    return seconds


class CrossRefQueryTitleAPI:
    """
    Tool for querying the metadata of a publication using its title.
    Crossref API doc: https://github.com/CrossRef/rest-api-doc
    """

    query_url: str = "https://api.crossref.org/works"
    page_size: int = 50
    rate_interval: float = 1
    max_limit: int = 1000

    def __init__(self, mailto: str):
        self.mailto = mailto

    def _query(
        self,
        query: str,
        rows: int = 5,
        offset: int = 0,
        sort: str = "relevance",
        order: str = "desc",
    ) -> list[dict]:
        """Fetch a raw page so exact and fuzzy searches can detect the last page."""
        response = requests.get(
            self.query_url,
            params={
                "query.bibliographic": query,
                "rows": rows,
                "offset": offset,
                "sort": sort,
                "order": order,
                "mailto": self.mailto,
            },
        )
        response.raise_for_status()
        # The limit header counts requests per interval, not records per page.
        interval = response.headers.get("x-rate-limit-interval", "1s")
        self.rate_interval = convert_time_str_to_seconds(interval)
        data = response.json()
        return data["message"]["items"] if data["status"] == "ok" else []

    def query(
        self,
        query: str,
        rows: int = 5,
        sort: str = "relevance",
        order: str = "desc",
        fuzzy_query: bool = False,
    ) -> list[dict]:
        """
        Query the metadata of a publication using its title.
        :param query: the title of the publication
        :param rows: the number of results to return
        :param sort: the sort field
        :param order: the sort order
        :param fuzzy_query: whether to return all items that match the query
        """
        rows = min(int(rows), self.max_limit)
        results = []
        for offset in range(0, rows, self.page_size):
            if offset:
                time.sleep(self.rate_interval)
            size = min(self.page_size, rows - offset)
            items = self._query(query, rows=size, offset=offset, sort=sort, order=order)
            if fuzzy_query:
                results.extend(items)
            else:
                for paper in items:
                    titles = paper.get("title")
                    if titles and titles[0].lower() == query.lower():
                        return [paper]
            if len(items) < size:
                break
        return results


class CrossRefQueryTitleTool(Tool):
    """
    Tool for querying the metadata of a publication using its title.
    """

    def _invoke(
        self, tool_parameters: dict[str, Any]
    ) -> Generator[ToolInvokeMessage, None, None]:
        query = tool_parameters.get("query")
        fuzzy_query = tool_parameters.get("fuzzy_query", False)
        rows = tool_parameters.get("limit")
        if rows is None or rows == "":
            rows = 50
        sort = tool_parameters.get("sort", "relevance")
        order = tool_parameters.get("order", "desc")
        mailto = self.runtime.credentials["mailto"]
        result = CrossRefQueryTitleAPI(mailto).query(
            query, rows, sort, order, fuzzy_query
        )
        for r in result:
            yield self.create_json_message(r)
