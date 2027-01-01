from typing import Any, Generator

from dify_plugin import Tool
from dify_plugin.entities.tool import ToolInvokeMessage
from seltz import (
    Seltz,
    SeltzAPIError,
    SeltzAuthenticationError,
    SeltzConfigurationError,
    SeltzConnectionError,
    SeltzRateLimitError,
    SeltzTimeoutError,
)
from seltz_public_api.proto.v1 import fetch_pb2

MAX_URLS = 20


def _split_urls(value: Any) -> list[str]:
    """Turn a comma-, space- or newline-separated string into a de-duplicated list of URLs."""
    if not value:
        return []
    items = value if isinstance(value, list) else str(value).replace(",", " ").split()
    urls: list[str] = []
    for item in items:
        url = str(item).strip()
        if url and url not in urls:
            urls.append(url)
    return urls


class SeltzFetchTool(Tool):
    """
    Tool for fetching the main content of web pages as Markdown with the Seltz API.
    """

    def _invoke(
        self, tool_parameters: dict[str, Any]
    ) -> Generator[ToolInvokeMessage, None, None]:
        urls = _split_urls(tool_parameters.get("urls"))
        if not urls:
            yield self.create_text_message("Error: At least one URL is required.")
            return
        if len(urls) > MAX_URLS:
            yield self.create_text_message(
                f"Error: At most {MAX_URLS} URLs can be fetched in one call."
            )
            return

        api_key = self.runtime.credentials.get("api_key")
        if not api_key:
            yield self.create_text_message("Error: Seltz API key is not configured.")
            return

        options: dict[str, Any] = {}
        max_age = tool_parameters.get("max_age_seconds")
        if max_age not in (None, ""):
            try:
                options["max_age_seconds"] = int(max_age)
            except (ValueError, TypeError):
                yield self.create_text_message(
                    "Error: 'max_age_seconds' must be a valid integer."
                )
                return

        try:
            client = Seltz(api_key=api_key)
            response = client.fetch(urls, **options)

            for result in response.results:
                if result.status == fetch_pb2.FETCH_STATUS_OK:
                    yield self.create_json_message(
                        {
                            "url": result.requested_url,
                            "final_url": result.final_url or result.requested_url,
                            "status": "ok",
                            "markdown": result.markdown,
                        }
                    )
                else:
                    yield self.create_json_message(
                        {
                            "url": result.requested_url,
                            "status": "error",
                            "error": result.error.code or "fetch_failed",
                            "message": result.error.message,
                        }
                    )

        except SeltzConfigurationError:
            yield self.create_text_message(
                "Configuration error: Please check your Seltz configuration."
            )
        except SeltzAuthenticationError:
            yield self.create_text_message(
                "Authentication error: Invalid API key. Please check your configuration."
            )
        except SeltzConnectionError:
            yield self.create_text_message(
                "Connection error: Unable to reach Seltz API. Please try again later."
            )
        except SeltzTimeoutError:
            yield self.create_text_message(
                "Timeout error: Request timed out. Please try again."
            )
        except SeltzRateLimitError:
            yield self.create_text_message(
                "Rate limit error: Too many requests. Please try again later."
            )
        except SeltzAPIError as e:
            yield self.create_text_message(
                f"API error: An error occurred while communicating with Seltz. {e}"
            )
        except Exception:
            yield self.create_text_message(
                "An unexpected error occurred while fetching the URLs."
            )
