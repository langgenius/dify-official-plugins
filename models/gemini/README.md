# Overview

- [Configure](#configure)

Gemini is a family of multimodal AI models from Google, designed to process and generate various types of data, including text, images, audio, and video. This plugin provides access to Gemini models via a single API key, enabling developers to build versatile multimodal AI applications.

## Gemini 4

Carbon, Neon, Hydrogen, and Helium accept text, images, audio, video, and PDFs.
All four models return text and support function calling, structured output, Google Search, URL context, and code execution.
Carbon and Neon require a paid API key.
They share a 1,048,576-token window across input, thinking, and output.
The output limit defaults to 65,536 tokens. Raising it enables automatic continuation within the remaining context.
The plugin allows 20 minutes per API hop for Gemini 4 models (15 minutes for image models).

| Model | Default thinking | Other levels | Standard input / output per million tokens (USD) |
| --- | --- | --- | --- |
| Carbon | Medium | Low, High | 4 / 20 |
| Neon | High | Low, Medium, Xhigh | 3 / 15 |
| Hydrogen | High | Low, Medium, Xhigh | 1.50 / 7.50 |
| Helium | High | Minimal, Low, Medium, Xhigh | 1.50 / 7.50 |

`gemini-4-argon` is deprecated. Google routes requests for this ID to `gemini-4-carbon`, at Carbon's rates.

Implicit cache reads cost 5% of the input rate. Cache writes on Gemini 4 models are billed at 1.25× the input rate from 2027-01-12; Dify usage estimates do not yet include that surcharge. Output includes thinking tokens. [Model pricing](https://aistudio.google.com/docs/pricing) · [Long decode](https://aistudio.google.com/docs/long-decode)

Usage includes the tokens retrieved by tools.
Google bills URL context and code execution results at the input rate and bills Search queries separately.
When a response combines Search with a paid tool, Google reports one token count for both.
The input cost shown in Dify is an upper bound for that response. [Tool pricing](https://aistudio.google.com/docs/pricing#pricing-for-tools)

## Image generation

| Model | Model ID | Output resolutions |
| --- | --- | --- |
| Nano Banana 3 | `gemini-nano-banana-3` | 1K, 2K, 4K, 8K |
| Nano Banana 2 | `gemini-3.1-flash-image` | 512, 1K, 2K, 4K |
| Nano Banana 2 Lite | `gemini-3.1-flash-lite-image` | 1K only |
| Nano Banana Pro | `gemini-3-pro-image` | 1K, 2K, 4K |

Select an aspect ratio from the options for your model. Dify accounts for image output tokens separately from text and thinking tokens. [Image generation](https://aistudio.google.com/docs/image-generation)

## Configure
After installing the Gemini plugin, configure it with your API key, which you can get from Google. Enter the key in the Model Provider settings and save.

![](./_assets/gemini-01.png)

If you use `url` mode for `MULTIMODAL_SEND_FORMAT` in gemeni and other vision models meantime, you can set `Files URL` to gain better performance.

`Validate Model` is optional. It sets the model used to validate credentials when saving the provider (default: `gemini-flash-lite-latest`). Set it if your API key or `Base URL` proxy cannot access the default model.

`Enable request metadata` is optional and disabled by default. Turning it on attaches `dify_app_id` and `dify_source` to each Gemini request as `labels` on `GenerateContentConfig`, so usage can be attributed to a specific Dify app in Cloud Billing. The opt-in applies to the `generate_content` route only; the Interactions API does not surface labels in its billing breakdown and is intentionally left untouched. The Dify session lookup is best-effort: if the session context is not initialized, no labels are attached and the request is sent unchanged.

## Flash aliases

Google can change the models behind `gemini-flash-latest` and `gemini-flash-lite-latest`.
The plugin uses the [model version returned by Google](https://ai.google.dev/api/generate-content#GenerateContentResponse) to look up the installed model's price, including service tier adjustments.
If the response omits the version or the catalog has no matching price, Dify shows the token counts and a zero cost estimate. Google may still bill the request.
Choose a specific model for predictable pricing and model-specific sampling and thinking controls.

## Files

Gemini processes PDFs, Microsoft Office and OpenDocument files (`.doc`/`.docx`/`.dotx`, `.xls`/`.xlsx`, `.ppt`/`.pptx`, `.odt`/`.ods`/`.odp`), plus plain-text formats (`.txt`, `.md`, `.html`, `.csv` and more), as well as images, audio and video. Payloads with a generic MIME type (`application/octet-stream` or empty) are resolved by their file extension.

By default files are uploaded with the Gemini Files API, which stores them for 48 hours. The `Use inline file mode` parameter embeds files directly in the request instead. The plugin enforces its own safety limits on file payloads: per-file caps for inline mode (50 MB for documents/PDFs, 20 MB for images and audio, 100 MB for video/other), plus an aggregate cap on the inline file bytes of a request. The aggregate cap is tightened to 20 MB once the request contains an image or audio part; a request with only documents/video keeps the 100 MB aggregate. Uploads through the Files API are additionally capped at 100 MB per file by the plugin (a resource guard for the plugin container). These are plugin-side guards measured in file bytes — not the API's own limits: the Gemini API allows up to 2 GB per file via the Files API, and its inline/request limits count the serialized request (base64 payloads expand by ~33% and prompt/system instructions are included), so a request the plugin accepts can still be rejected by the API if it exceeds the API's own request limit. If a payload exceeds a plugin guard, the request fails with a clear error instead of silently switching to the Files API. File uploads are cached per credentials, so identical bytes uploaded under different API keys are never shared.

When a file is fetched from an external URL, the plugin rejects non-global addresses (private, loopback, link-local, CGNAT, multicast, NAT64 and reserved ranges), non-standard ports, and HTTP redirects. URLs under the configured `Files URL` prefix are operator-controlled and trusted, so they may point at internal addresses. DNS rebinding remains a known limitation: the destination is validated before the connection, so a hostname that re-resolves between validation and connection could bypass the check (a TOCTOU limitation shared with pre-flight validation approaches in official plugins).

