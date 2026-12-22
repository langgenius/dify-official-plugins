from collections.abc import Generator, Mapping
from typing import Any
from urllib.parse import urlsplit

import requests
from dify_plugin.entities.datasource import (
    WebsiteCrawlMessage,
    WebSiteInfo,
    WebSiteInfoDetail,
)
from dify_plugin.interfaces.datasource.website import WebsiteCrawlDatasource


class JinaReaderDatasource(WebsiteCrawlDatasource):
    _jina_reader_endpoint = "https://r.jina.ai/"
    _request_timeout = (10, 60)

    def _get_website_crawl(
        self, datasource_parameters: Mapping[str, Any]
    ) -> Generator[WebsiteCrawlMessage, None, None]:
        # Ignore saved multi-page crawl options; Reader now reads only the requested URL.
        url = self._normalize_url(datasource_parameters.get("url"))
        try:
            page = self._read_page(url)
            yield self.create_crawl_message(
                WebSiteInfo(web_info_list=[page], status="completed", total=1, completed=1)
            )
        except Exception as error:
            raise ValueError(f"An error occurred: {error!s}") from error

    @staticmethod
    def _normalize_url(raw_url: Any) -> str:
        if not isinstance(raw_url, str) or not (url := raw_url.strip()):
            raise ValueError("URL is required.")
        parsed = urlsplit(url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("URL must be a valid http or https URL.")
        return url

    def _read_page(self, url: str) -> WebSiteInfoDetail:
        api_key = (self.runtime.credentials.get("api_key") or "").strip()
        headers = {"Accept": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        response = requests.get(
            self._jina_reader_endpoint + url,
            headers=headers,
            timeout=self._request_timeout,
        )
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict) or not isinstance(payload.get("data"), dict):
            raise ValueError("Unexpected response format from Jina Reader.")
        page = payload["data"]
        content = page.get("content")
        if content is None:
            content = ""
        elif not isinstance(content, str):
            raise ValueError("Unexpected content format from Jina Reader.")
        return WebSiteInfoDetail(
            source_url=page.get("url") or url,
            title=page.get("title") or "",
            description=page.get("description") or "",
            content=content,
        )
