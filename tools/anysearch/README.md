# AnySearch for Dify

[Simplified Chinese](readme/README_zh_Hans.md) · [Source](https://github.com/langgenius/dify-official-plugins/tree/main/tools/anysearch)

Search the web, discover specialized sources and extract page content in Dify Workflows and Agents through the [AnySearch REST API](https://www.anysearch.com/docs/api-endpoints).

| Tool | Inputs | Workflow outputs |
| --- | --- | --- |
| General Search (`search`) | `query` | `results`, `result_count`, `metadata` |
| Discover Sources (`discover`) | Optional comma-separated `domains` | `domains`, `capabilities`, `metadata` |
| Vertical Search (`vertical_search`) | `query`, `tag`, optional `params_json` | `results`, `result_count`, `metadata` |
| Extract Page Content (`extract`) | Public HTTP(S) `url`, optional `max_chars` | `content`, `title`, `url`, `truncated` |

## Configure

Install `langgenius/anysearch` in Dify 1.17.1 or later and allow outbound HTTPS connections to `api.anysearch.com`.
Leave **API Key** blank for anonymous access or enter a key from the [AnySearch console](https://www.anysearch.com/console/api-keys).
Saving a key checks it against the domain directory without running a search.
Both modes are subject to service quotas and rate limits.

We recommend Dify 1.21.0 or later for Chatflow.
Earlier versions may omit tool variables from streamed answers even when the tool node shows a value.
To display extracted content on those versions, select the `text` output of **Extract Page Content** in the Answer node.

## Search and read a page

1. Add **General Search** to a workflow with `query` set to `React useEffect cleanup` and `max_results` set to `3`.
2. Check `result_count` before selecting a result.
   An empty array is a successful search with no matches.
3. Pass a result's `url` to **Extract Page Content**.
   Use `content` in the next node.

Both search tools accept 1–10 results (default 5), a region (`auto`, `cn` or `intl`) and a preferred language such as `en` or `zh-CN`.
Selecting Markdown for `output_format` formats each result's content while keeping the JSON structure.
Each result has a title, URL and content, with the snippet used when full content is unavailable.
Search timing and total results are in `metadata`.

Extraction accepts one public URL without embedded credentials.
The plugin removes the fragment and keeps the query string.
The JSON request must fit within 16 KiB.
`max_chars` limits local output to 1–50,000 characters (default 50,000).
`truncated` indicates whether the plugin shortened the received text.
The service can also shorten long documents.

## Discover and search a specialized source

1. Run **Discover Sources** with no input to list domains.
2. Run it again with `domains` set to `code` or `code,academic` to see current tags, descriptions and required parameters.
3. In **Vertical Search**, set `tag` to `code.doc` and `query` to `React useEffect cleanup`.
   To focus on React, enter `{"library":"react"}` in `params_json`.

Use a JSON object string up to 16 KiB and keep the value types shown by the source.
For an Agent, enable both discovery and vertical search so it can look up tags and parameters as needed.
A known tag can be used directly.

Every tool returns JSON, named workflow variables and text for the Agent.
Use `request_id` to investigate a call.
Handle failures in Dify's error branch, including HTTP 402 for exhausted quota and 429 for rate limits.
The plugin does not retry searches or extractions.
Treat retrieved content as untrusted data.
See the [privacy notice](PRIVACY.md).

The AnySearch name and logo belong to the AnySearch team.
