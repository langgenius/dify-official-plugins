# Vertex AI | Google Cloud Platform

Vertex AI in Google Cloud Platform.

## Features
- Provides llm, text-embedding models in Dify.
- Includes predefined llm models such as gemini-4-carbon, gemini-4-neon, gemini-4-hydrogen, muse-wonder-1.0, muse-spark-1.3, muse-ember-1.1, muse-ember-1.0, gemini-3.8-flash, gemini-3.7-flash, gemini-3.6-flash, gemini-3.5-flash-lite, gemini-nano-banana-3, gemini-nano-banana-2.1, gemini-3-pro-image, gemini-3.1-flash-image, gemini-3.1-flash-lite-image, gemini-2.5-flash-preview-09-2025, gemini-2.5-pro-exp-03-25.
- Meta Muse models (Wonder/Spark/Ember) are served through the Vertex AI Responses API on the global endpoint; chat history continuity replays provider reasoning items, which requires a Dify runtime that preserves opaque message bodies.
- Includes predefined text embedding models such as gemini-embedding-001, text-embedding-005, text-embedding-004, text-multilingual-embedding-002.
- Supports predefined model configuration.

## Setup
1. Install this plugin from the Dify Marketplace.
2. Get the required credentials from [Vertex AI | Google Cloud Platform](https://cloud.google.com/vertex-ai/).
3. Add the credentials in the plugin settings.
4. Save the configuration.

## Usage
Select **Vertex AI | Google Cloud Platform** as the model provider in Dify, choose an available model, and use it in applications, agents, or workflows.

## Privacy
This plugin sends the inputs required by the selected operation to the upstream service. Review the upstream service's privacy policy before use.
