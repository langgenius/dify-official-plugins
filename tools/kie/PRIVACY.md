# Privacy Policy

## Data Collection & Authentication
The Kie AI plugin authenticates requests using a workspace-configured Kie AI API Key (`Authorization: Bearer`) issued at [https://kie.ai/api-key](https://kie.ai/api-key).

## Data Processing
- Text prompts, generation parameters, and optional reference media URLs supplied to the plugin are transmitted over HTTPS exclusively to Kie AI's API endpoints (`https://api.kie.ai/api/v1/jobs/createTask`, `https://api.kie.ai/api/v1/jobs/recordInfo`, and `https://api.kie.ai/api/v1/chat/credit`, or a workspace-configured `kie_api_base` URL).
- Generated image, video, and audio files are fetched from the result URLs returned by Kie AI and delivered directly to the Dify workflow or agent response.
- When a workspace administrator configures a custom `kie_api_base` URL, requests and the `Authorization: Bearer` API key header are sent to that configured endpoint; workspace administrators should only configure trusted HTTPS endpoints.
- API keys and Bearer tokens are redacted from all raised exception messages and logs.

## Data Retention
- This plugin does not persist prompts, credentials, or generated media outside Dify's managed credential store and active request lifecycle.
- For Kie AI platform data retention and privacy terms, refer to [https://kie.ai/privacy](https://kie.ai/privacy) and [https://docs.kie.ai/](https://docs.kie.ai/).

## Contact
For questions or issues regarding this plugin, open an issue in `langgenius/dify-official-plugins` or `Kie-AI/mcp-server`.
