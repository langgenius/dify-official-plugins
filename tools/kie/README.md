# Kie AI Plugin for Dify

Official [Kie AI](https://kie.ai/) multimodal generation tools for Dify workflows and agents, powered by Kie AI's unified asynchronous task API (`POST /api/v1/jobs/createTask` and `GET /api/v1/jobs/recordInfo`).

## Tools Included

1. **Kie AI Image Generation (`kie_image`)**: Generate or reference-edit images (`z-image`, `google/imagen4`, `seedream/5.0-lite-text-to-image`, `flux-2/pro-text-to-image`, or any active Kie AI image model slug).
2. **Kie AI Video Generation (`kie_video`)**: Generate text-to-video or image-to-video clips (`kling-2.6/text-to-video`, `kling-2.6/image-to-video`, `veo3_fast`, `wan/2-6-text-to-video`, or any active Kie AI video model slug), with optional non-blocking webhook callback submission.
3. **Kie AI Music Generation (`kie_music`)**: Generate full songs, vocals, or instrumentals via `ai-music-api/generate` (`V5`, `V4_5PLUS`, `V4_5`, `V4`, `V3_5`).

## Setup

1. Create an API key at [https://kie.ai/api-key](https://kie.ai/api-key).
2. In Dify **Tools -> Kie AI -> Authorize**, enter your **Kie AI API Key**.
3. Add `Kie AI Image Generation`, `Kie AI Video Generation`, or `Kie AI Music Generation` to your Agent or Workflow.

## Documentation

- API Reference: [https://docs.kie.ai/](https://docs.kie.ai/)
- Model Catalog: [https://kie.ai/market](https://kie.ai/market)
