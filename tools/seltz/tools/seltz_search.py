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


def _split_list(value: Any) -> list[str]:
    """Turn a comma- or space-separated string into a list of non-empty items."""
    if not value:
        return []
    if isinstance(value, list):
        return [str(v).strip() for v in value if str(v).strip()]
    return [item.strip() for item in str(value).replace(",", " ").split() if item.strip()]


class SeltzSearchTool(Tool):
    """
    Tool for searching the web with the Seltz API.
    """

    def _invoke(
        self, tool_parameters: dict[str, Any]
    ) -> Generator[ToolInvokeMessage, None, None]:
        query = tool_parameters.get("query", "")
        if not query:
            yield self.create_text_message("Error: Search query is required.")
            return

        try:
            max_documents = int(tool_parameters.get("max_documents") or 10)
        except (ValueError, TypeError):
            yield self.create_text_message(
                "Error: 'max_documents' must be a valid integer."
            )
            return

        api_key = self.runtime.credentials.get("api_key")
        if not api_key:
            yield self.create_text_message("Error: Seltz API key is not configured.")
            return

        options: dict[str, Any] = {"max_results": max_documents}
        for key in ("scope", "from_date", "to_date", "tier"):
            value = tool_parameters.get(key)
            if isinstance(value, str) and value.strip():
                options[key] = value.strip()
        for key in ("include_domains", "exclude_domains"):
            domains = _split_list(tool_parameters.get(key))
            if domains:
                options[key] = domains

        try:
            client = Seltz(api_key=api_key)
            response = client.search(query, **options)

            if not response.documents:
                yield self.create_text_message(
                    f"No documents found for query: {query}"
                )
                return

            for document in response.documents:
                result = {"url": document.url, "content": document.content}
                if document.published_date:
                    result["published_date"] = document.published_date
                yield self.create_json_message(result)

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
                "An unexpected error occurred during the search."
            )
