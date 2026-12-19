## Overview
Azure OpenAI Service is a cloud-based platform that provides access to advanced AI models developed by OpenAI, integrated with Microsoft's Azure infrastructure. This plugin allows users to leverage cutting-edge generative AI capabilities such as LLMs, text embedding, speech-to-text (STT), and text-to-speech (TTS) for various applications, ensuring security and compliance through Azure's robust framework.

## Configure
Once the plugin is installed, configure your Azure OpenAI Service Model by providing the Model Type, Deployment Name, API Endpoint URL, Authentication Method, and the Base Model. The API Version is optional when your endpoint already uses the Azure OpenAI `v1` path, for example `https://<resource>.openai.azure.com/openai/v1/`.

### Read Timeout (Self-hosted Community Edition)

Set the optional process environment variable `AZURE_OPENAI_READ_TIMEOUT=600` to
change the Azure OpenAI SDK read timeout to 600 seconds. When absent, it defaults
to 300 seconds. Values must be positive, finite numbers of seconds; decimals
(for example `0.5`) and surrounding whitespace are accepted. Explicitly empty,
whitespace-only, malformed, zero, negative, NaN, or infinite values raise a
`ValueError` naming `AZURE_OPENAI_READ_TIMEOUT` when a client is constructed;
they do not fall back to the default.

This setting applies to all shared Azure OpenAI clients: LLMs (Chat Completions
and Responses), embeddings, speech-to-text, text-to-speech, and credential
validation, for both dated and `/openai/v1` endpoints with API key or Microsoft
Entra ID authentication. It changes only the read timeout; connect remains 5
seconds, write 10 seconds, pool 315 seconds, and SDK `max_retries` remains 1.
The read timeout limits inactivity while waiting for response data, including
gaps between streaming chunks, not total request or stream duration. Retries
can make the overall operation take longer.

The setting is deployment-wide: all workspaces served by these plugin processes
use the same configured read timeout.

For a directly launched plugin (including remote debugging), set the variable
in the plugin process environment. For a daemon-managed plugin, a **compatible
plugin daemon that forwards `AZURE_OPENAI_READ_TIMEOUT` to plugin subprocesses
is required**. Daemons whose `BuildPluginCommandEnv` allowlist omits it strip
the variable even if it is present in the daemon container. This plugin change
alone does not provide daemon forwarding or guarantee that a released daemon
includes it.

In Docker Compose, ensure the variable reaches `services.plugin_daemon`.
Current Dify Compose configurations include `.env` in `env_file`; older or
customized setups may need an explicit override such as:

```yaml
services:
  plugin_daemon:
    environment:
      AZURE_OPENAI_READ_TIMEOUT: "${AZURE_OPENAI_READ_TIMEOUT:-600}"
```

Set `AZURE_OPENAI_READ_TIMEOUT=600` in the Compose `.env`, or set a literal
value in that override. A host `.env` may only supply Compose interpolation;
its presence alone does not ensure the daemon container or plugin inherits
the variable. Recreate the daemon container after changing its environment
so new plugin processes and cached SDK clients pick up the setting. There
is no hot reload. The plugin's `.env.example` is a development example, not
configuration for a plugin already installed inside the daemon.

This does not increase independent outer limits such as
`PLUGIN_MAX_EXECUTION_TIMEOUT`, `PLUGIN_DAEMON_TIMEOUT`, workflow limits, or
reverse-proxy timeouts. Review those separately when allowing longer calls.

### Base Model Configuration

The Base Model field determines how the plugin routes requests and handles model parameters. You can choose from predefined base models (e.g., gpt-4o, gpt-4-turbo) or use the **Custom** option for unlisted Azure OpenAI model families.

For `gpt-6.2-astra`, `gpt-6.2-sol`, and `gpt-6.1-terra`, select the matching predefined **Base Model**.
Enter the name you assigned in Azure under **Deployment Name**, even if it differs from the model name.
For all three models, the plugin uses the Responses API and sets a context window of 1,050,000 tokens and a maximum output of 128,000 tokens.

#### When to Use Custom

Select **Custom** when:
- Your Azure OpenAI resource has a model family not yet available in the predefined list
- You want to use a deployment without waiting for a plugin release that adds explicit support

When **Custom** is selected, you must provide:
1. **Custom Base Model** — the underlying model-family name (e.g., `gpt-6`, `gpt-5.5`) that identifies the model generation. This drives parameter routing and API selection (not the deployment name).
2. **Model Context Size** — the model's context window (default: 128,000 tokens). Adjust this to match your model's actual context limit.
3. **Upper Bound for Max Tokens** — the maximum output token limit for this model (default: 16,384 tokens). Set this to the model's maximum completion length.

The Custom option enables version-agnostic routing for new model generations: gpt-5+ models automatically use the Responses API or Chat Completions route as appropriate, and reasoning families (o-series, gpt-5+) have parameters mapped correctly without manual intervention.

Automatic routing does not make every reasoning setting valid. For `gpt-6-astra`, `gpt-6.1-sol`, `gpt-6.2-astra`, and `gpt-6.2-sol`, the plugin rejects `reasoning_effort=none` before sending the request to Azure, including when you use **Custom** or an older configuration. Use a supported effort such as `medium` instead. `gpt-6.1-terra` supports `none`.

#### Credential Validation

When you validate credentials, the plugin performs a test request to your Azure OpenAI resource. If validation fails, the error message will include a list of models actually available in your resource (e.g., "Available models in this resource: gpt-4o, gpt-6.1-sol, ..."). This advisory information helps you verify that your Base Model selection and Deployment Name match what your Azure resource serves.

### Web Search (Azure native)

This plugin supports Azure OpenAI native Web Search for models that use the Responses API path in this provider.

Available model parameters:
- **Enable Web Search** (`enable_web_search`): Enables `tools: [{"type": "web_search"}]`.
- **Web Search Country** (`web_search_user_country`): Optional ISO 3166-1 alpha-2 country code (for example, `US`, `JP`).
- **Allowed Domains** (`web_search_allowed_domains`): Optional allowlist of domains (comma/newline-separated).
- **Include Source Metadata** (`web_search_include_sources`): Optional opt-in flag to request `include=["web_search_call.action.sources"]`.

Notes:
- Web Search is controlled by Azure subscription settings and can be blocked by admins.
- Grounding with Bing terms, privacy, and pricing apply.
- If your endpoint/API version does not support Web Search for the selected model, Azure will return an API error.

### Authentication Methods

This plugin supports two authentication methods:

#### 1. API Key Authentication (Default)
- Select "API Key" as the authentication method
- Provide your Azure OpenAI API Key
- Find your API key in Azure Portal

#### 2. Microsoft Entra ID (Service Principal)
- Select "Microsoft Entra ID (Service Principal)" as the authentication method
- No API Key is required - uses Azure Active Directory for authentication
- Provide the following credentials from your Azure AD App Registration:
  - **Application (Client) ID**: Your Azure AD application client ID
  - **Directory (Tenant) ID**: Your Azure AD tenant ID
  - **Client Secret Value**: Your Azure AD application client secret value (not the Secret ID)
- Each user/workspace can have different credentials
- Enhanced security with centralized identity management
- Suitable for production environments and automated workflows

**Prerequisites:**
1. Create an App Registration in Azure AD (Azure Portal → Azure Active Directory → App registrations → New registration)
2. Generate a client secret for the application (Certificates & secrets → New client secret)
3. Copy the **Value** (not the Secret ID) when the secret is created
4. Assign the "Cognitive Services User" role to the Service Principal on your Azure AI Services resource:
   - Go to your Azure AI Services resource
   - Access Control (IAM) → Add role assignment
   - Select "Cognitive Services User" role
   - Assign to your App Registration
5. Wait up to 5 minutes for role assignment to propagate

**Note:** The credentials you enter are specific to your configuration and are not shared with other users.

**Reference:** [Configure Microsoft Entra ID for Azure OpenAI](https://learn.microsoft.com/azure/ai-foundry/foundry-models/how-to/configure-entra-id)

### Request Metadata (Optional)

This plugin supports an optional "Enable request metadata" credential that attaches Dify app information to Azure OpenAI Chat Completions requests as metadata, enabling filtering in the Azure OpenAI Usage Dashboard.

When enabled on the Chat Completions route:
- Attaches `dify_app_id` and `dify_source` as metadata
- Automatically sets `store=true` (required by Azure OpenAI API: metadata is only accepted when store is enabled)
- Requests and responses are persisted to Stored Completions on your Azure OpenAI resource

Responses API requests, including credential-validation requests, use `store=false` to opt out of response storage. Request metadata is skipped on this route even when the credential is enabled; keep "Enable request metadata" Disabled for this route.

**Requirements:**
- API Version of `2024-10-01-preview` or newer, OR a versionless `/openai/v1` endpoint
- On older API versions, metadata is skipped rather than failing the request

**Default:** Disabled

**Data Storage:** When request metadata is attached on the Chat Completions route, requests and responses are persisted on your Azure OpenAI resource with the same data-storage context as Azure OpenAI's standard logging. Data does not leave Azure and is not used to train foundation models.

**Reference:** [Azure OpenAI Data Privacy](https://learn.microsoft.com/en-us/azure/foundry/responsible-ai/openai/data-privacy)

<img src="./_assets/azure_openai-01.png" width="400" />
