# Seltz

Seltz is a web knowledge API for AI agents, LLMs and RAG systems. It serves web search and page content from its own crawler, index and reranker, with sources for every result.

## Features

- **Search**: web search with a choice of data set (web, news, Wikipedia, people, companies, financial reports), date range and domain filters
- **Fetch**: the main content of up to 20 web pages as Markdown, with boilerplate removed
- **Built for agents**: every parameter an agent sets has a description it can act on

## Configuration

### Getting Your API Key

1. Sign up on the Seltz console: https://console.seltz.ai
2. Go to "API Keys" and click "Create" to generate a new key
3. Copy your API key

### Plugin Setup

1. Install the Seltz plugin in Dify
2. Authorize it with your Seltz API key

## Tools

### Seltz Search

| Parameter       | Type   | Required | Default | Description |
| --------------- | ------ | -------- | ------- | ----------- |
| query           | string | Yes      | -       | The search query |
| max_documents   | number | No       | 10      | Maximum documents to return |
| scope           | select | No       | web     | Data set: `web`, `news`, `wikipedia`, `people`, `companies`, `financial-reports` |
| from_date       | string | No       | -       | Only results published on or after this point, in UTC: `2025-10-28`, a datetime, or an offset such as `now-7d` |
| to_date         | string | No       | -       | Only results published on or before this point, same formats |
| include_domains | string | No       | -       | Comma-separated domains to restrict results to |
| exclude_domains | string | No       | -       | Comma-separated domains to leave out |
| tier            | select | No       | pro     | `pro` adds a ranking stage for higher precision, `base` is faster |

Each result contains `url`, `content` and, when known, `published_date`.

Put time periods in `from_date` and `to_date` rather than in the query: search does not filter on dates written in the query text.

### Seltz Fetch

| Parameter       | Type   | Required | Default | Description |
| --------------- | ------ | -------- | ------- | ----------- |
| urls            | string | Yes      | -       | Up to 20 absolute http or https URLs, separated by commas or new lines |
| max_age_seconds | number | No       | -       | How old a stored copy may be before the page is fetched live; `0` always fetches live |

Each result contains the requested `url` and a `status`. A result with status `ok` carries `final_url` and `markdown`; a result with status `error` carries `error` (a code such as `timeout` or `url_not_accessible`) and `message`. Only successful URLs are billed.

## Error Handling

The plugin returns a readable message for configuration, authentication, connection, timeout, rate limit and API errors.

## Requirements

- Python 3.12+
- Seltz Python SDK 1.21+

## Links

- [Seltz documentation](https://docs.seltz.ai/?utm_source=dify&utm_medium=integration&utm_campaign=dify-plugin)
- [Seltz console](https://console.seltz.ai/?utm_source=dify&utm_medium=integration&utm_campaign=dify-plugin)
- [Dify documentation](https://docs.dify.ai)
