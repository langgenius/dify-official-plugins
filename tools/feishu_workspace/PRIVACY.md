# Privacy

This plugin connects Dify to Feishu / Lark. It talks **only** to the official Feishu / Lark Open Platform:

- Feishu: `open.feishu.cn` (API) and `accounts.feishu.cn` (sign-in page)
- Lark: `open.larksuite.com` (API) and `accounts.larksuite.com` (sign-in page)

No other service, proxy or relay is contacted, and no data is sent to the plugin author.

## What is stored

- **App ID / App Secret** are stored by Dify as plugin credentials (the secret encrypted by Dify).
- **Per-user tokens** ("Each user signs in" mode): each Dify user's Feishu access and refresh token is kept in this
  plugin's storage inside your Dify, encrypted with a key derived from the App Secret. Rotating the App Secret signs
  everyone out. A user can remove their token at any time with the *Sign out* tool.
- **Pending sign-ins**: a random state, the PKCE verifier and the authorization code, kept for at most 15 minutes.

## What is sent

Tool calls send the parameters you or the agent provide (document IDs, message text, event details, …) to the
Feishu / Lark Open Platform and return its answer to Dify. *New Messages* and *Chat Context* read the messages the signed-in person can see
(and the names of their senders) only when a workflow or agent calls them; nothing is stored by the plugin. Tokens and secrets never appear in tool output.

Data you read or write through the tools is governed by Feishu / Lark's own privacy policy and your organization's settings.
