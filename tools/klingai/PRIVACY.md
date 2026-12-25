# Privacy Policy

## Data Collection & Authentication Modes
The Kling AI plugin supports three authentication modes configured by your Dify workspace administrator:

1. **Each user signs in (OAuth 2.1 + PKCE)**: Connects each chat user's own Kling AI account (`kling.ai` for Global or `klingai.com` for Mainland China) using OAuth 2.1 Authorization Code + `S256` PKCE and RFC 7591 Dynamic Client Registration (`client_name: "Dify"`).
2. **OAuth Bearer Token (MCP)**: Uses a workspace-level OAuth access token for Kling AI MCP (`https://kling.ai/mcp/plugin` or `https://klingai.com/mcp/plugin`).
3. **API Key (OpenAPI)**: Uses a workspace-level Kling AI OpenAPI key against `https://api-singapore.klingai.com/v1` (Global) or `https://api-beijing.klingai.com/v1` (Mainland China).

## Data Processing
- Prompts, uploaded reference images/frames, and generation parameters are sent over HTTPS exclusively to Kling AI's official endpoints in the selected region (`kling.ai` / `api-singapore.klingai.com` or `klingai.com` / `api-beijing.klingai.com`).
- Generated videos and images are retrieved directly from Kling AI's output URLs and returned to Dify as binary outputs.
- Secrets (API keys, OAuth tokens, refresh tokens, and PKCE verifiers) are redacted from error messages and logs.

## Data Retention
- **API Key / OAuth Bearer Token modes**: No user data or media is retained beyond the active request.
- **Each user signs in mode**:
  - Per user: the user's OAuth `access_token`, optional `refresh_token`, expiration timestamp, and `client_id` are stored inside Dify's isolated `session.storage`, sealed/authenticated with keys derived from the workspace's OAuth configuration (`kling_domain`, `oauth_client_id`, `oauth_redirect_uri`, `runtime.user_id`).
  - Pending sign-in flows store a temporary random `state`, `S256` PKCE `code_verifier`, short redirect token (`start`), and transient authorization `code` until redeemed or expired (15 minutes).
  - A user can clear their stored sign-in at any time using the `klingai_sign_out` tool. Changing region, OAuth Client ID, or Callback URL invalidates prior stored tokens.

## OAuth Scopes Requested
- `generation.create`: Submit image and video generation tasks and request upload tickets.
- `generation.read`: Query generation status and capabilities (`who_am_i`, `query_tasks`).
- `account.credit.read`: Read account capability/tier availability.

## Contact
For privacy or plugin support inquiries, contact `chenweibiao@kling.ai` or open an issue in `langgenius/dify-official-plugins`.
