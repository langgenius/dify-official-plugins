# Vertex AI | Google Cloud Platform

Vertex AI in Google Cloud Platform.

## Features
- Provides llm, text-embedding models in Dify.
- Includes predefined llm models such as gemini-4-carbon, gemini-4-neon, gemini-4-hydrogen, gemini-helium, muse-wonder-1.0, muse-spark-1.3, muse-ember-1.1, muse-ember-1.0, gemini-3.8-flash, gemini-3.7-flash, gemini-3.6-flash, gemini-3.5-flash-lite, gemini-nano-banana-3, gemini-nano-banana-2.1, gemini-3-pro-image, gemini-3.1-flash-image, gemini-3.1-flash-lite-image, gemini-2.5-flash-preview-09-2025, gemini-2.5-pro-exp-03-25.
- Meta Muse models (Wonder/Spark/Ember) are served through the Vertex AI Responses API on the global endpoint; chat history continuity replays provider reasoning items, which requires a Dify runtime that preserves opaque message bodies.
- Includes predefined text embedding models such as gemini-embedding-001, text-embedding-005, text-embedding-004, text-multilingual-embedding-002.
- Supports predefined model configuration.

## Setup
1. Install this plugin from the Dify Marketplace.
2. Get the required credentials from [Vertex AI | Google Cloud Platform](https://cloud.google.com/vertex-ai/).
3. Add the credentials in the plugin settings.
4. Save the configuration. The plugin checks your credentials by calling Vertex AI with `gemini-3.5-flash-lite`. If you set **Global-only Models (optional)**, include `gemini-3.5-flash-lite` in the comma-separated list so the credential check uses the global endpoint regardless of your configured location.

## Usage
Select **Vertex AI | Google Cloud Platform** as the model provider in Dify, choose an available model, and use it in applications, agents, or workflows.

### Gemini 4

[Argon, Carbon, Neon and Hydrogen](https://docs.cloud.google.com/gemini/platform/models/model-versions) use the configured `us` or `eu` multi-region endpoint unless listed under **Global-only Models**; other locations use the global endpoint.
Gemini Helium (`gemini-helium`) is served from global/`us` only. Configuring any other location (including `eu`) fails with an explicit error instead of silently routing to global — the global endpoint provides no data-residency or in-region processing guarantee. To opt in to global routing for Helium, add `gemini-helium` to **Global-only Models**, or set the location to `us`/`global`. Video parts are sent without an explicit processing mode and use static processing on the locked SDK (automatic processing requires a newer SDK).
The catalog shows [standard global rates](https://cloud.google.com/model-garden/pricing). Usage estimates add 10% for non-global regions. Cache writes on Gemini 4 models carry a 1.25× input-rate surcharge from 2027-01-12; current usage estimates do not include that surcharge.
The default output budget is 65,536 tokens, including thinking.
The SDK automatically continues beyond each 65,536-token segment (32,768 for non-streaming Argon and Carbon).
Input and output share a 1,048,576-token context.

## Privacy
This plugin sends the inputs required by the selected operation to the upstream service. Review the upstream service's privacy policy before use.
