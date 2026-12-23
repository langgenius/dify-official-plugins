# Exa plugin privacy

This plugin sends HTTPS requests to `https://api.exa.ai`. Each request includes your Exa API key for authentication and the integration name `dify-official-plugin`. Credential validation sends a search for the word “test” with a one-result limit.

Search and Answer send your query and selected settings, including any domain filters, dates, country code or system prompt. Contents sends the requested URLs, subpage keywords and extraction settings. Exa may fetch those pages. Avoid sending confidential prompts, private URLs or access tokens in query strings.

The plugin returns results, extracted text, answers, citations and response metadata to Dify. It does not maintain a separate data store or send analytics to other services. Your Dify deployment and Exa process data according to their own settings and policies.
