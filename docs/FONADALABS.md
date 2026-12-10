# FonadaLabs speech-to-text provider

This document describes the FonadaLabs ASR workflow in Dify. It covers provider configuration, microphone input, uploaded media, long recordings, and verification.

## Prerequisites

- A FonadaLabs Capture V3 API key.
- A Dify installation with the FonadaLabs model provider/plugin installed.
- Network access from the Dify API/plugin runtime to the FonadaLabs endpoint.
- Audio or video input in a supported format, such as WAV, MP3, M4A, MP4, or WebM.

## Configure the provider

1. Open **Settings → Model Providers**.
2. Select **FonadaLabs**.
3. Enter the Capture V3 API key and the provider endpoint required by your FonadaLabs account.
4. Select the source language, or leave it on automatic detection when supported.
5. Save the provider configuration.
6. Confirm that the FonadaLabs speech-to-text model is enabled for the workspace.

Keep API keys in Dify secrets or environment configuration. Do not commit credentials, local `.env` files, or deployment-specific URLs.

## Enable audio and video uploads

For a Chatflow or workflow that accepts files:

1. Open the workflow's **Features** panel.
2. Enable **File Upload**.
3. Add **Audio** and **Video** to the supported file types. Image-only uploads will reject media with `File extension not supported`.
4. Set an appropriate upload limit and maximum number of files.
5. Publish the workflow after saving the feature configuration.

The User Input node should expose both the text query and the uploaded file array. The ASR step reads the uploaded files, sends audio to FonadaLabs, and passes the resulting transcript to the chat model as text context.

## Microphone dictation

Enable **Speech to Text** in the workflow features and grant microphone permission in the browser. Record a short phrase, stop recording, and verify that the recognized text appears in the user input before the workflow runs.

## Uploaded audio and video

Attach a supported audio or video file in the chat preview and submit a request such as:

> Transcribe the uploaded audio exactly. Do not summarize or omit any words.

The workflow should:

1. Validate the file type and size.
2. Extract or convert the audio track when the input is a video.
3. Split large recordings into bounded chunks.
4. Transcribe each chunk through FonadaLabs with retries for temporary failures.
5. Join chunk transcripts in order.
6. Provide the complete transcript to the downstream chat model.

## Testing checklist

Use a short recording containing a known sentence first. Then test:

- Microphone dictation.
- A small WAV or MP3 upload.
- An MP4 or WebM video containing speech.
- A long recording that requires chunking.
- A temporarily unavailable provider or rate-limit response to verify retries.
- An exact-transcription prompt and a separate summarization prompt.

The transcript should be complete, ordered, and visible to the downstream model. A failed request should show an actionable error and offer retry rather than silently returning an empty answer.

## Troubleshooting

- **Unsupported file type:** enable Audio and Video under File Upload, then save and publish the workflow.
- **Microphone denied:** allow microphone access for the Dify origin in the browser site settings.
- **Workflow stuck on syncing:** verify the Dify web, API, and websocket services use the same public HTTP/HTTPS and WS/WSS URLs, then recreate the websocket service.
- **Large upload fails:** confirm the reverse proxy, Dify upload limit, and FonadaLabs request limits; use chunking for long recordings.
- **Transcript appears but the model is silent:** confirm the transcript is inserted into the LLM node's user/context messages and that the selected model supports text responses.

## Security and contribution notes

Never commit API keys, cookies, local database files, or runtime `.env` backups. Provider changes should include focused tests for configuration, upload validation, chunking/retry behavior, and transcript propagation. Link the related issue in the pull request and include the required Contributor License Agreement confirmation.
