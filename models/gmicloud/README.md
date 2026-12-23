## Overview

GMI Cloud is a cloud-based GPU infrastructure platform that provides high-performance AI model inference services. With an OpenAI-compatible API, GMI Cloud delivers fast and reliable access to popular large language models including DeepSeek, Qwen, Zhipu (ZAI), MiniMax, and Moonshot Kimi models.

## Key Features

- **OpenAI-Compatible API**: Seamless integration with standard OpenAI client libraries and tools.
- **Multiple Model Families**: Access to DeepSeek, Qwen, Zhipu (ZAI), MiniMax, Moonshot, OpenAI, Google, and Anthropic models.
- **High Performance**: Optimized GPU infrastructure for fast inference and low latency.
- **Streaming Support**: Real-time streaming responses for chat completions.
- **Tool Calling**: Built-in support for function calling and tool use.
- **Custom Model Support**: Deploy and use your own fine-tuned models.
- **Flexible Endpoints**: Support for custom API endpoints for enterprise deployments.

## Configure

After installing the plugin, you will need the following to configure GMI Cloud:

1. **Get your API Key**: Sign in to the [GMI Cloud console](https://console.gmicloud.ai/user-setting/organization/api-key-management) and create an API key.
2. **Configure in Dify**: Open **Settings → Model Provider**, find **GMI Cloud**, and enter your API key in the `API Key` field.
3. **Custom Endpoint (Optional)**: If your organization uses a custom endpoint, fill in the `API Endpoint URL` field. Otherwise, the plugin defaults to `https://api.gmi-serving.com/v1`.
4. **Save**: Click "Save" to activate the plugin. Dify will validate your credentials by calling the `/v1/models` endpoint.

## Built-in Models

The plugin ships with the following preset models you can use immediately:

- **DeepSeek**: `deepseek-ai/DeepSeek-V4-Pro`, `deepseek-ai/DeepSeek-V4.1-Flash`, `deepseek-ai/DeepSeek-V4-Flash`, `deepseek-ai/DeepSeek-V3-0324`
- **Qwen**: `Qwen/Qwen3.8-Max`, `Qwen/Qwen3.8-Flash`, `Qwen/Qwen3-32B-FP8`, `Qwen/Qwen3-Next-80B-A3B-Instruct`, `Qwen/Qwen3-235B-A22B-Thinking-2507-FP8`, `Qwen/Qwen3-Coder-480B-A35B-Instruct-FP8`
- **Zhipu (ZAI)**: `zai-org/GLM-5.2-FP8`, `zai-org/GLM-5-FP8`
- **MiniMax**: `MiniMaxAI/MiniMax-M3`
- **Moonshot**: `moonshotai/kimi-k3`, `moonshotai/Kimi-K2.5`, `moonshotai/Kimi-K2-Thinking`, `moonshotai/Kimi-K2-Instruct-0905`
- **OpenAI**: `openai/gpt-5.4-pro`, `openai/gpt-5.4`, `openai/gpt-5.4-mini`, `openai/gpt-5.4-nano`
- **Google**: `google/gemini-3.1-pro-preview`, `google/gemini-3.1-flash-lite-preview`
- **Anthropic**: `anthropic/claude-opus-4.6`, `anthropic/claude-sonnet-4.6`
