## Overview

Configure OpenAI-compatible language, reranking, text embedding, speech-to-text and text-to-speech models in Dify.

## Configure

Add each model separately.
This plugin does not automatically import models from `/v1/models`.
Copy the full model ID from your provider's catalog into **Model Name**, including the prefix in IDs such as `vendor/chat-model`.
If you use a local name, enter the upstream ID in **model name for API endpoint**.
Set the context size and supported features for that model.

For a gateway that serves both routes under `/v1`, use the same **API Base URL** for both models.

| Type | API Base URL | Request sent by the plugin |
| --- | --- | --- |
| LLM (Chat) | `https://gateway.example/v1` | `POST /v1/chat/completions` |
| Text Embedding | `https://gateway.example/v1` | `POST /v1/embeddings` |

Include the gateway's version prefix once if it requires one.
The plugin appends the operation path, so leave `/chat/completions` and `/embeddings` out of the base URL.
Chat mode requires Chat Completions support.
For a model that only supports the Messages API, use a provider that supports that API.
Use a key with access to the selected model.
Saving the configuration can send a billable validation request.

![](./_assets/openai_api_compatible-01.png)

### Web search sources

Leave **Web search sources** blank unless your Responses API provider supports `tools[].sources`.
If the provider accepts multiple source IDs, separate them with commas.

To use [Doubao Search Custom](https://docs.volcengine.com/docs/ark/web-search?lang=zh), first activate it in the Volcengine Ark console.
In Dify's model settings, select **Responses API** and enter only `doubao` in **Web search sources**.
Save the model, then enable **Web Search** in the LLM node.

### Prompt caching

For **Chat** models using **Chat Completions**, leave **Prompt Cache** off unless the gateway accepts a top-level `cache_control` field.
For example, [Claude on OpenRouter](https://openrouter.ai/docs/guides/best-practices/prompt-caching#anthropic-claude) can reuse a long, unchanged prompt prefix across turns.
Start with 5 minutes for requests close together.
The 1-hour option costs more per cache write and can help when turns are farther apart.
When saving model credentials through Dify's API, include `mode=chat` and `api_type=chat_completions` alongside `prompt_cache=auto` (5 minutes) or `prompt_cache=auto_1h` (1 hour).

### Request metadata

`Enable request metadata` is optional and disabled by default. When it is set to `Enabled`, every LLM request carries two extra headers:

| Header | Value |
| --- | --- |
| `x-dify-app-id` | The Dify app that triggered the request |
| `x-dify-user-id` | The Dify end-user ID passed to the model |

A gateway or self-hosted proxy can use them to attribute traffic and spend per app. The app ID is only present when the call runs inside a Dify app, and Dify does not expose a workflow run ID to model plugins, so none is sent. Headers configured through the `Extra Headers` model parameter still win when both use the same name.

### Gateway examples

These examples show how model IDs and base URLs differ across gateways.
Check your provider's catalog for the protocols and models available to your account.

| Gateway | API Base URL | Example model ID |
| --- | --- | --- |
| DarkAPI | `https://api.darkapi.ai/v1` | `deepseek/deepseek-v4.1-flash` (chat) or `openai/text-embedding-3-small` (text embedding) |
| GetAPI | `https://api.getapi.pro/v1` | `openai/gpt-6.3-astra` |
| [Hubris](https://hubris.pro/models) | `https://api.hubris.pro/v1` | `anthropic/claude-sonnet-5` |
| TokenLab | `https://api.tokenlab.sh/v1` | `gpt-5.4-mini` |
| TokenSail | `https://api.tokensail.ai/v1` | `deepseek-v4-pro` |

For gateways that also serve reranking under `/v1`, the same base URL gives `POST /v1/rerank`.
To use a different route, set **Rerank Endpoint URL** to the full URL.
