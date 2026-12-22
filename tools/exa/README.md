# Exa for Dify

Use the official Exa plugin to find web pages, extract content from known URLs, or answer a question with sources.

Create an [Exa API key](https://dashboard.exa.ai/api-keys) and enter it in the Exa provider settings in Dify. Saving the key runs a one-result search for `test`. Exa usage charges may apply.

Each tool returns the Exa response as JSON for workflows and a Markdown version for readers. Treat retrieved content as untrusted input.

## Search with `exa_search`

Use this tool when you need a ranked list of sources. For example, ask for “Recent studies on battery recycling in Europe” and select `publication` to find scholarly work.

| Parameter | Meaning |
| --- | --- |
| `query` | Required search terms or question. |
| `search_type` | `auto` (default), `fast`, `instant`, `lite`, `deep-lite`, `deep`, or `deep-reasoning`. Exa marks `fast` and `instant` as legacy. |
| `num_results` | Request 1–100 results. Defaults to 10. Limits may vary by mode. |
| `category` | Optional focus on `company`, `publication`, `news`, `personal site`, `financial report`, or `people`. |
| `include_domains`, `exclude_domains` | Comma-separated domains or domain paths to allow or block. |
| `start_published_date`, `end_published_date` | Publication date bounds in ISO 8601 format, such as `2026-01-01`. |
| `user_location` | Two-letter ISO country code such as `US`. |
| `moderation` | Filter unsafe results. Off by default. |

Search also supports the extraction settings below. The `lite` mode uses indexed content and rejects `summary` and any explicit `max_age_hours`, including `-1`. Leave both date filters blank for `company` and `people`. Also leave `exclude_domains` blank for `people`.

## Extract pages with `exa_contents`

Pass known URLs directly or use the URLs from Search. Check `statuses` in the JSON for individual fetch failures.

| Parameter | Meaning |
| --- | --- |
| `urls` | Required list of 1–100 URLs separated by commas or newlines. Encode literal commas in URLs as `%2C`. |
| `livecrawl_timeout` | Time allowed for a live fetch, in milliseconds (1–90000). |
| `subpages` | Number of subpages to fetch per URL (0–100). Defaults to 0. |
| `subpage_target` | Keywords to prioritize, such as `team, careers`. |

### Extraction settings for Search and Contents

| Parameter | Meaning |
| --- | --- |
| `highlights` | Include relevant excerpts. On by default for both tools. Search uses Exa's dynamic highlights. |
| `text` | Include full page text. Off by default for Search and on for Contents. |
| `summary` | Generate a summary per page. Off by default. |
| `max_age_hours` | Leave blank to use cached pages when available and fetch missing pages. Use `0` for live content, `-1` for cache only, or 1–720 for a maximum cache age in hours. If a refresh fails, Exa may return an older copy. |

## Ask `exa_answer`

Use this tool for a synthesized answer with numbered sources. The tool always requests a complete response with streaming disabled.

| Parameter | Meaning |
| --- | --- |
| `query` | Required question. |
| `text` | Include the full text of cited pages. Off by default. |
| `model` | `exa` (default), `exa-pro`, `exa-research`, or `exa-fast`. |
| `system_prompt` | Optional instructions for the answer's style and format. |
| `user_location` | Two-letter ISO country code such as `BR`. |

## Finding similar pages

Exa [deprecated `POST /findSimilar`](https://exa.ai/docs/deprecations#findsimilar) and advises against using it in new integrations. The official plugin omits this endpoint. Use `exa_contents` to read the original page if needed, then describe its subject in an `exa_search` query. Search has no direct URL-similarity equivalent.
