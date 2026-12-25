# Kling AI Tool Plugin for Dify

Official Kling AI plugin for Dify workflows and agents supporting **Text-to-Video**, **Image-to-Video** (with start/end keyframes), and **Image Generation & Editing** across both **Global (`kling.ai`)** and **Mainland China (`klingai.com`)** accounts.

## Authentication Modes

### 1. Each User Signs In — OAuth 2.1 + PKCE (`S256`) + Auto-DCR (MCP)
Recommended for chat assistants and multi-user workspaces. Users authorize with their own Kling AI account over `/mcp/plugin`:
1. Install the plugin and open **Endpoints** in the plugin detail view to create the **Kling AI Sign-in** endpoint and copy its `/klingai/callback` URL.
2. In **Dify Console → Tools → Kling AI → Authorize**, set **Authentication Mode** to `Each user signs in (OAuth 2.1 + PKCE)`, choose **Region** (`Global (kling.ai)` or `China Mainland (klingai.com)`), and paste the `/klingai/callback` URL into **Sign-in Callback URL**.
3. Leave **OAuth Client ID** blank to automatically register a public PKCE client via Kling AI RFC 7591 Dynamic Client Registration (`POST /auth/register`, `client_name: "Dify"`), or enter a pre-registered public client ID.
4. On a chat user's first request, the tool prompts them with a sign-in link, exchanges the authorization code using `S256` PKCE + RFC 8707 `resource`, refreshes tokens automatically, and supports `klingai_sign_out`.

### 2. OAuth Bearer Token (MCP)
For shared workspace automation where an OAuth 2.1 access token scoped to `https://kling.ai/mcp/plugin` or `https://klingai.com/mcp/plugin` is already provisioned.

### 3. API Key (OpenAPI Key — Backwards Compatible)
For backend pipelines using a Kling OpenAPI Key from [Global Console](https://kling.ai/dev/api-key) or [China Console](https://klingai.com/dev/api-key).

## Remote MCP Endpoints
- Global: `https://kling.ai/mcp/plugin` ([Guide](https://kling.ai/app/mcp/guide))
- China Mainland: `https://klingai.com/mcp/plugin`
