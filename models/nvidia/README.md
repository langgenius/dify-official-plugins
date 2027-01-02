# NVIDIA API Catalog

The NVIDIA API Catalog provider connects Dify to models served through NVIDIA
Build. It supports LLM, text-embedding, and rerank models, with bundled
predefined models and customizable entries for other model IDs.

## Setup

1. Install the NVIDIA API Catalog plugin in Dify.
2. Get an API key from [NVIDIA Build](https://build.nvidia.com/explore/discover).
3. Open the **API Catalog** provider settings, enter the key in **API Key**, and
   save the provider credentials. The key is stored at provider level and is
   reused for model requests; you do not enter it for each model.
4. Choose a predefined model or add a customizable model.

Provider-key validation reads NVIDIA's live model catalog, then fast-probes
a small embedding model — a successful probe validates the key in about a
second, without waiting on chat-model scheduling queues. If the probe is
inconclusive (e.g. the key is not entitled for that embedding model),
validation falls back to pinging up to two chat models from the catalog
under an overall time budget. If the catalog request fails for another
reason, validation uses a fallback candidate list. A catalog or probe
response with HTTP `401` is reported as an invalid key.

## Predefined models

Version `0.0.32` includes these curated models:

### LLMs

- `moonshotai/kimi-k3.1-pro`
- `qwen/qwen4-35b-a3b`
- `nvidia/nemotron-3-ultra-550b-a55b`
- `nvidia/nemotron-3-nano-omni-30b-a3b-reasoning`
- `z-ai/glm-5.3-flash`
- `nvidia/nemotron-3.5-super-vl-120b-a12b`
- `minimaxai/minimax-m3.1-flash`
- `nvidia/nemotron-3.5-lightning-30b-a3b`
- `nvidia/nemotron-3.5-bolt-e4b`
- `poolside/laguna-xs-2.1`
- `stepfun-ai/step-5-preview`
- `thinkingmachines/inkling-2-mini`

### Text embedding

- `snowflake/arctic-embed-l`

### Rerank

- `nvidia/llama-3.2-nv-rerankqa-1b-v2`
- `nvidia/llama-nemotron-rerank-1b-v2`

These choices are bundled with the plugin; the API key does not populate the
Dify model list at runtime. Add another model manually as described below.

## Add a customizable model

1. In the provider's model settings, choose **Add Model** and select the
   customizable model option.
2. Enter the model's full ID in **Model Name**, including its organization
   prefix when present. Use the exact ID expected by the NVIDIA endpoint.

Model-specific settings depend on the model type:

- **LLM:** Leave **API Base URL** empty to use
  `https://integrate.api.nvidia.com/v1`. **Completion mode** defaults to
  `chat`; you can select `completion`. **Model context size** is optional, and
  **Upper bound for max tokens** defaults to `4096`.
- **Text embedding:** The plugin resolves the endpoint from the model ID unless
  you set **Embeddings Endpoint URL** to a full endpoint URL. The predefined
  `snowflake/arctic-embed-l` uses its mapped retrieval endpoint. For an
  `nvidia/<model>` ID, the plugin uses the API Base URL (or the NVIDIA Build
  default) followed by `/embeddings`. Other organization IDs use
  `https://ai.api.nvidia.com/v1/retrieval/{org}/{slug}/embeddings`.
- **Rerank:** **Rerank API Base URL** defaults to
  `https://ai.api.nvidia.com/v1`. Predefined IDs use their mapped endpoints.
  For other IDs, the plugin derives a route in the form
  `/retrieval/{org}/{slug}/reranking`. You can set `rerank_endpoint_url` to a
  full URL ending in `/reranking` to use that endpoint directly.

LLM and embedding entries can also set **Model context size**. LLM entries can
override the max-token upper bound.

For derived retrieval URLs, `{org}` is the ID prefix before `/` (or `nvidia`
if the ID has no `/`), and periods in the model slug become underscores.

### Catalog validation and schema metadata

During LLM and embedding credential validation, the plugin checks the model
ID against the `/models` endpoint. If a valid NVIDIA Build catalog does not
contain the exact ID, validation fails and may include up to three close-match
suggestions. If the catalog cannot be read, validation continues to the
inference ping. A missing ID on a custom API endpoint is advisory rather than
a hard failure.

Rerank validation treats the catalog check as advisory because the general
model catalog does not list rerank models; the request to the configured
rerank endpoint is the authoritative check.

For customizable LLMs, the plugin enriches the model schema only with metadata
returned by the catalog: `context_window` sets context size, `supports_tools`
adds tool-call, multi-tool-call, and stream-tool-call features,
`model_type: vlm` adds vision, and the `supports_structured_output` and
`supports_thinking` flags add their corresponding features. Missing metadata
leaves the base schema unchanged. This enrichment does not add models to
Dify's model list.

## Embedding input types

For embedding model IDs that support NVIDIA's `input_type` field, Dify's
`DOCUMENT` input type is sent as `passage` and `QUERY` is sent as `query`.
Other model IDs do not receive the field by default. If a supported model
returns HTTP `400` with an error mentioning `input_type`, the plugin retries
once without that field.

## Document attachments

Attached documents are converted to text before being sent to the model:
PDF and DOCX files are text-extracted, plain-text files are decoded. The
NVIDIA endpoints accept only text/image/video content parts, so raw files
are never forwarded. Image-only (scanned) PDFs contain no extractable text;
the plugin sends a short note saying so instead of silently dropping the
attachment. Other document types and audio attachments fail with a clear
error. Extracted text is capped (200k characters per document). Documents
delivered by URL are fetched only from public addresses (every redirect
hop is validated, with a total time budget); deployments whose file URLs
are internal should use Dify's base64 send format (the default).

## Deprecated models

Older LLM entries, `NV-Embed-QA`, and `nv-rerank-qa-mistral-4b:1` remain in the
provider definitions with `deprecated: true`, so existing apps can still
resolve their saved model selections. NVIDIA has retired these models
upstream, so invoking them will fail. To use a supported replacement, add its
full model ID as a customizable model and update the app's model selection;
the plugin does not convert deprecated predefined entries automatically.

## Version 0.0.32 changes

- PDF extraction now runs in a killable child process (forkserver/spawn,
  terminated on timeout) with aggregate work budgets; the bounded thread
  pool remains as fallback when process creation is unavailable.
- Document downloads connect directly to the already-validated addresses
  (no second DNS lookup), with the socket registered before connecting so
  caller timeouts interrupt connect, TLS handshake, header, and body
  phases alike — including between multiple candidate addresses.

## Version 0.0.29 changes

- Document downloads connect directly to the already-validated addresses
  (no second DNS lookup) with the socket registered before connecting, so
  caller timeouts interrupt connect, TLS handshake, header, and body
  phases alike and worker slots recover.

## Version 0.0.28 changes

- Document downloads connect to the already-validated addresses with the
  socket registered before connecting, so caller timeouts interrupt
  connect/handshake/header/body phases alike and worker slots recover.

## Version 0.0.27 changes

- Document downloads are interrupted at the socket level on timeout
  (connect, headers, and body phases alike) so bounded worker pools
  recover instead of stranding; PDF extraction likewise runs under a
  hard deadline on a bounded pool, and DOCX capture is incremental
  within oversized paragraphs.

## Version 0.0.26 changes

- Document downloads now run under a hard wall-clock deadline on a shared
  bounded worker pool (saturated pools fail fast; timed-out reads are
  interrupted so workers recover), and PDF/DOCX extraction enforces
  aggregate work and text budgets during parsing, marking output as
  truncated only when extraction actually stops early.

## Version 0.0.24 changes

- Hardens document extraction further: DOCX text is gathered before any
  clearing (valid documents extract correctly), PDF extraction enforces an
  aggregate text budget during parsing, and downloads enforce the deadline
  across DNS resolution and slow-drip streams.

## Version 0.0.23 changes

- Hardens document ingestion further: parser-level DTD refusal for DOCX
  (defusedxml), an absolute download deadline covering DNS resolution and
  slow-drip streams, bounded PDF/DOCX extraction memory, and sanitized
  fetch errors with no exception chaining.

## Version 0.0.22 changes

- Document attachments (PDF, text, DOCX) are now extracted to text and sent
  to the model instead of being silently dropped by the OpenAI-compatible
  adapter; unsupported types and audio fail with a clear error. URL-backed
  documents are fetched with per-hop public-address validation, an absolute
  download deadline, bounded extraction (parser-level DTD refusal for DOCX),
  and sanitized errors (signed URLs are never echoed).

## Version 0.0.19 changes

- Inkling 2 Mini now ships its verified API defaults (temperature 1,
  top_p 1, max_tokens 1024) instead of platform template values, plus a
  **Reasoning Effort** setting (none/minimal/low/medium/high/xhigh/max).
  Select `none` for the minimum-effort preset; per NVIDIA's model card,
  minimum effort may not fully suppress reasoning output on this model.

## Version 0.0.17 changes

- Sampling parameters now ship with each model's own API defaults where
  NVIDIA publishes them in its official schemas; models without a published
  default ship without a preset, so the server default applies. Customizable
  models likewise ship without preset sampling defaults.
- Adds a **Thinking** toggle to model settings for models verified to accept
  `chat_template_kwargs.enable_thinking=false` (Nemotron Ultra, Nemotron 3.5
  Super VL, Lightning and Bolt). Turning it off disables thinking/reasoning
  output so no reasoning tags appear. Models that cannot disable reasoning
  (e.g. Step 5, whose schema forbids it) do not expose the toggle.

## Version 0.0.15 changes

- Adds twelve curated LLMs, one text embedding model, and two rerank models
  (configurations verified against NVIDIA's official model documentation).
- Bounds provider-validation latency: an embedding fast-path probe validates
  typical keys in about a second; chat ping candidates (at most two) remain
  as fallback under an overall time budget (NVIDIA Build free-tier queueing
  can make a single chat ping wait well over 30 seconds).
- Adds customizable models, catalog-aware validation, and catalog metadata
  enrichment for customizable LLMs.
- Replaces the retired fixed provider-validation ping with live catalog
  lookup and candidate-model pings.
- Adds model-specific embedding and rerank endpoint resolution and marks
  retired legacy model entries as deprecated.
