## Overview

This plugin provides access to models that are OpenAI-compatible, including LLMs, reranking, text embedding, speech-to-text (STT), and text-to-speech(TTS) models. Developers can easily add models by providing configuration parameters such as the model name and API key.

## Configure

Configure the OpenAI-API-compatible model by providing its core details (Type, Name, API Key, URL) and adjusting further options like completion, context, and token limits, as well as streaming and vision settings. Save when done.

![](./_assets/openai_api_compatible-01.png)

### Request metadata

`Enable request metadata` is optional and disabled by default. When it is set to `Enabled`, every LLM request carries two extra headers:

| Header | Value |
| --- | --- |
| `x-dify-app-id` | The Dify app that triggered the request |
| `x-dify-user-id` | The Dify end-user ID passed to the model |

A gateway or self-hosted proxy can use them to attribute traffic and spend per app. The app ID is only present when the call runs inside a Dify app, and Dify does not expose a workflow run ID to model plugins, so none is sent. Headers configured through the `Extra Headers` model parameter still win when both use the same name.

### Chat and text embeddings on the same gateway

Set **API Base URL** to the shared path before `/chat/completions` or `/embeddings`. The standard chat and text embedding adapters append those paths to the base you enter. If the gateway serves both under `/v1`, include `/v1` once for each model.

For example, configure these two models from the [DarkAPI catalog](https://darkapi.ai/models) separately. Keep the full model ID, including the provider prefix.

| Field | Chat | Text embedding |
| --- | --- | --- |
| Type | `LLM` | `Text Embedding` |
| Model Name | `deepseek/deepseek-v4.1-flash` | `openai/text-embedding-3-small` |
| API Base URL | `https://api.darkapi.ai/v1` | `https://api.darkapi.ai/v1` |
| Completion mode | `Chat` | N/A |

Enter a key with access to the selected model in **API Key**. Validation sends a request that may incur a charge. If the gateway receives `POST /embeddings` but expects `POST /v1/embeddings`, check the base URL on the embedding model.

### TokenLab example

TokenLab can be configured through this plugin with the OpenAI-compatible API surface:

| Field | Value |
| --- | --- |
| Type | `LLM` |
| Model Name | `gpt-5.4-mini` |
| API Key | Your TokenLab API key |
| API Base URL | `https://api.tokenlab.sh/v1` |
| Completion mode | `Chat` |

Use `https://api.tokenlab.sh/v1` for LLM/chat models. For other model types, check the endpoint path in the provider’s documentation.

Other TokenLab chat models can be added the same way, for example `gpt-5.5`, `claude-opus-4-8`, `claude-sonnet-5`, `gemini-3.5-flash`, `grok-4.3`, `qwen3.7-max`, `deepseek-v4-pro`, `deepseek-v4-flash`, `glm-5.2`, `minimax-m3`, and `kimi-k2.7-code`.

TokenLab also provides native endpoint families such as Responses, Anthropic Messages, and Gemini-compatible APIs. This OpenAI-API-compatible plugin uses TokenLab's `/v1` OpenAI-compatible endpoint.

### Hubris example

[Hubris](https://hubris.pw) is a ruble-billed OpenAI-compatible LLM gateway (400+ models) that can be configured through this plugin:

| Field | Value |
| --- | --- |
| Type | `LLM` |
| Model Name | `claude-sonnet-5` |
| API Key | Your Hubris API key (create at [hubris.pw/keys](https://hubris.pw/keys)) |
| API Base URL | `https://api.hubris.pw/v1` |
| Completion mode | `Chat` |

Other Hubris models can be added the same way — see the full catalog at [hubris.pw/models](https://hubris.pw/models).
