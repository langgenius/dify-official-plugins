# Lazu Model Provider for Dify

Connect Dify to [Lazu](https://lazu.ai) — an open-source AI gateway with a built-in usage ledger
and per-key hard budget caps ([GitHub](https://github.com/lazu-ai/lazu)).

## Features

- **Predefined & customizable models**: Ready-to-use presets for Claude, GPT, Gemini, DeepSeek,
  Kimi, and embedding models (`text-embedding-3-large`, `text-embedding-3-small`, `BAAI/bge-m3`),
  plus custom model support for any newly added or self-hosted model ID.
- **Hosted or self-hosted**: Defaults to `https://api.lazu.ai/v1`, and accepts a custom API Base
  URL for self-hosted Lazu deployments (e.g., `http://localhost:3001/v1`).
- **Fast credential validation**: Verifies API keys against `GET /v1/models` without spending
  inference tokens.

## Configuration

1. Create an API key in the [Lazu Console](https://lazu.ai/console/keys) (or your self-hosted
   Lazu instance).
2. In Dify, open **Settings → Model Provider → Lazu** and enter your **API Key**.
3. Optionally set **API Base URL** if you are connecting to a self-hosted Lazu gateway.
4. Use any predefined model immediately, or add custom model IDs from `GET /v1/models`.
