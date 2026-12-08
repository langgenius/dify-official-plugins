from collections.abc import Generator, Mapping
from typing import Any

import requests
from dify_plugin.entities.datasource import (
    WebsiteCrawlMessage,
    WebSiteInfo,
    WebSiteInfoDetail,
)
from dify_plugin.interfaces.datasource.website import WebsiteCrawlDatasource


class JinaReaderDatasource(WebsiteCrawlDatasource):
    _jina_reader_endpoint = "https://r.jina.ai/"

    def _get_website_crawl(
        self, datasource_parameters: Mapping[str, Any]
    ) -> Generator[WebsiteCrawlMessage, None, None]:
        # Ignore saved multi-page crawl options; Reader now reads only the requested URL.
        try:
            page = self._read_page(datasource_parameters["url"])
            yield self.create_crawl_message(
                WebSiteInfo(web_info_list=[page], status="completed", total=1, completed=1)
            )
        except Exception as error:
            raise ValueError(f"An error occurred: {error!s}") from error

    def _read_page(self, url: str) -> WebSiteInfoDetail:
        api_key = (self.runtime.credentials.get("api_key") or "").strip()
        headers = {"Accept": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        response = requests.get(self._jina_reader_endpoint + url, headers=headers, timeout=30)
        response.raise_for_status()
        page = response.json()["data"]
        return WebSiteInfoDetail(
            source_url=page.get("url") or url,
            title=page.get("title") or "",
            description=page.get("description") or "",
            content=page["content"],
        )
