# Outlook

English | [简体中文](readme/README_zh_Hans.md) | [日本語](readme/README_ja_JP.md)

Integrate Microsoft Outlook with Dify through Microsoft Graph to read, draft, send, reply to, forward, and organize email, and to manage calendar events and availability.

**Version:** 1.1.0 | **Minimum Dify version:** 1.7.0

## Authorization modes

| Mode | Mailbox accessed | Best for | Tool `Mailbox` parameter |
|---|---|---|---|
| **OAuth** | The Microsoft account connected in the Dify console, shared by all users of that credential | Workflows or apps targeting one fixed mailbox | Not supported |
| **Service Principal** | An administrator-configured mailbox (`Default Mailbox` or tool `Mailbox`) accessed as the app | Automated workflows on organization or shared mailboxes | Supported (node form field) |
| **Each user signs in** | Each chat user's own Microsoft mailbox via their personal sign-in | Multi-user chat agents | Not supported |

Multiple credentials can coexist on the plugin.
Each agent or workflow node selects which credential to use.

## Tools

| Category | Tool (`ID`) | Purpose |
|---|---|---|
| Email | **List Messages** (`list_messages`), **Get Message** (`get_message`) | List inbox or folder messages and fetch full message details and attachment IDs |
| Email | **Download Attachment** (`download_attachment`) | Download a file attachment from a message into Dify |
| Email | **Send Message** (`send_message`) | Send a new plain-text email directly with optional small file attachments |
| Email | **Draft Email** (`draft_email`), **List Draft Emails** (`list_draft_emails`) | Create a new draft email and list existing drafts |
| Email | **Add Attachment to Draft** (`add_attachment_to_draft`), **Send Draft** (`send_draft`) | Attach files to an existing unsent draft and send it |
| Email | **Reply** (`reply_message`), **Reply All** (`reply_all_message`), **Forward** (`forward_message`) | Create native reply or forward drafts (with optional immediate send and attachments) |
| Email | **Prioritize Email** (`prioritize_email`), **Flag Email** (`flag_email`) | Set message importance or follow-up flag status |
| Calendar | **List Calendar Groups** (`list_calendar_groups`), **List Calendars** (`list_calendars`) | Discover calendar groups (such as shared calendars) and list calendars |
| Calendar | **List Events** (`list_events`), **Search Events** (`search_events`) | List calendar events or search by keyword and date range |
| Calendar | **Get Schedule (Free/Busy)** (`get_schedule`) | Check free/busy availability for email addresses or a calendar group |
| Calendar | **Create Event** (`create_event`), **Get Event** (`get_event`), **Update Event** (`update_event`), **Delete Event** (`delete_event`) | Create, inspect, update, and delete calendar events |
| Account | **Sign Out of Outlook** (`outlook_sign_out`) | Remove the current user's stored sign-in in **Each user signs in** mode |

## Step 1: Register an app in Microsoft Entra ID

Every mode uses a Microsoft Entra ID app registration.
See [Microsoft's app registration quickstart](https://learn.microsoft.com/en-us/entra/identity-platform/quickstart-register-app) for portal navigation details.

1. In the Microsoft Entra admin center, create a new app registration.
   Choose an account type that matches your audience: single tenant for one organization, or a compatible multi-tenant or personal-account registration if you plan to use `common` or personal Microsoft accounts.
2. Under **Overview**, copy the **Application (client) ID** and **Directory (tenant) ID**.
3. Under **API permissions** > **Add a permission** > **Microsoft Graph**, add the permissions required for your chosen mode:

   | Permissions | Type | Required by |
   |---|---|---|
   | `Mail.Read`, `Mail.ReadWrite`, `Mail.Send`, `Calendars.ReadWrite`, `Calendars.Read.Shared`, `offline_access` | Delegated | OAuth, Each user signs in |
   | `Mail.ReadWrite`, `Mail.Send`, `Calendars.ReadWrite` | Application | Service Principal |

4. Grant admin consent when required.
   Service Principal requires admin consent, and organizational deployments of delegated modes should also grant admin consent to avoid consent blocks for standard users.
   Organizational policies or personal accounts may still show authentication or consent prompts.
5. Under **Certificates & secrets** > **Client secrets**, create a new secret and copy its **Value** immediately (do not copy the **Secret ID**).

   ![Copy the client secret Value](_assets/entra-client-secret.png)

6. Every mode also provides a **Microsoft Cloud** setting (`Global`, `US Government`, `US Government DoD`, or `China` operated by 21Vianet) that switches both the sign-in host and Microsoft Graph endpoint together.

## Step 2: Configure a mode in Dify

### OAuth

1. In Dify, open **Plugins** > **Outlook** and click the settings icon next to **Add OAuth**.
2. Copy the redirect URI shown in the dialog and add it under **Authentication** > **Add Redirect URI** > **Web** in your Entra app registration.
3. Enter **Client ID**, **Client Secret**, and **Tenant ID** (leave blank or `common` only with a compatible multi-tenant or personal-account registration), select **Microsoft Cloud**, and save.

   ![OAuth client settings](_assets/dify-oauth-client-settings.png)

4. Click **Add OAuth** and sign in with the Microsoft account whose mailbox the tools will share.

### Service Principal

1. Ensure the app has the Graph **Application** permissions from Step 1 with admin consent granted.
   Because Microsoft Graph application grants and Exchange RBAC grants are additive, a scoped Exchange RBAC assignment alone does not narrow an existing organization-wide Entra application grant.
   Administrators who need mailbox-scoped access should follow Microsoft's complete [RBAC for Applications in Exchange Online](https://learn.microsoft.com/en-us/exchange/permissions-exo/application-rbac) procedure, including removing or replacing conflicting unscoped grants.
2. In Dify, open **Plugins** > **Outlook** > **Add API Key**, choose **Service Principal**, and fill in **Tenant ID** (your directory ID, not `common`), **Client ID**, **Client Secret**, **Default Mailbox** (for example `support@contoso.com`), and **Microsoft Cloud**.
3. On save, the plugin acquires an app token and reads the default mailbox inbox to verify access.
4. To override the default mailbox for an agent tool or workflow node, set **Mailbox** in that tool's configuration form.

### Each user signs in

1. In **Plugins** > **Outlook** > **ENDPOINTS**, click **+**, enter a name, save, and copy the generated public HTTPS `.../outlook/callback` URL.

   ![Copy the endpoint callback URL](_assets/dify-endpoint-url.png)

   If a self-hosted Dify instance displays `http://localhost/...`, set `ENDPOINT_URL_TEMPLATE=https://<your-dify-domain>/e/{hook_id}` in `docker/.env` and restart the API service (`docker compose up -d api`) with your deployment configuration so Dify generates the public HTTPS callback URL.
2. In your Entra app registration, open **Authentication** > **Add Redirect URI** > **Web** and add that exact `https://.../outlook/callback` URL.
3. In Dify **Plugins** > **Outlook** > **Add API Key**, set **Mode** to **Each user signs in**, enter **Tenant ID** (recommended to restrict sign-in to your directory), **Client ID**, **Client Secret**, **Sign-in Callback URL**, and **Microsoft Cloud**, and leave **Default Mailbox** empty.

   ![Per-user authorization form](_assets/dify-per-user-form-bottom.png)

4. Add **Outlook** tools (including `outlook_sign_out`) to your agent, and select this credential in the Outlook credential menu rather than an OAuth or Service Principal credential.

   ![Select the per-user credential on the agent](_assets/agent-credential.png)

5. Add instructions like the following to your agent prompt:

   ```
   You can use the Outlook tools to access the current user's own mailbox and calendar.
   - If a tool returns a sign-in link, give the exact link to the user, ask them to sign in and return to chat, and retry the same tool after they reply.
   - Create a draft instead of sending unless the user explicitly asks you to send.
   - Never fabricate email or calendar data; report tool errors accurately.
   - Call outlook_sign_out when the user asks to sign out or switch accounts.
   ```

6. On first use, the tool returns a sign-in link valid for 15 minutes.
   The user should return to the chat promptly (within about 10 minutes) so the authorization code can be redeemed before it expires.
   If the code expires before redemption, retrying the tool issues a fresh 15-minute link.

## Usage notes

### Read mail and compose a new message

- Use `list_messages` to find a message, then pass its ID to `get_message` for the body and attachment IDs.
  Pass a message ID and an attachment ID to `download_attachment` to retrieve a file.
- For a new message, use `draft_email`, optionally add files with `add_attachment_to_draft`, and pass the same `draft_id` to `send_draft` after review.
  Use `list_draft_emails` to find existing drafts.
- Use `send_message` when you want to send a new message immediately.

### Reply, Reply All, and Forward

- `reply_message` and `reply_all_message` require `message_id` and `comment`.
  Outlook selects the reply recipients and preserves the original conversation and quoted message.
- `forward_message` requires `message_id`, `to_recipients`, and `comment`, and preserves the original email content and attachments through Outlook.
- Put only new reply or forward text in `comment`.
  `body_type` defaults to `text` (escaping HTML and preserving line breaks) and also accepts `html`.
- `send` defaults to `false` to create a draft and return `draft_id` and `web_link` for review before calling `send_draft`.
  For workflows processing untrusted incoming email, pin `send=false` and require review before calling `send_draft`.
- `additional_to` and `additional_cc` accept comma-separated addresses, preserving existing To/Cc groups and skipping case-insensitive duplicates.
- For `reply_message`, `reply_all_message`, `forward_message`, and `add_attachment_to_draft`, newly attached files can be up to 25 MiB each in Global and China clouds, while US Government and US Government DoD clouds accept only new files below 3 MiB.
  `send_message` does not support large-file uploads, so keep its attachments small (a few MB total) or use the draft flow.
  Tenant total message size limits and [Microsoft upload session limits](https://learn.microsoft.com/en-us/graph/api/attachment-createuploadsession?view=graph-rest-1.0) for shared or delegated mailboxes still apply.
- If recipient updates or attachment uploads fail on `reply_message`, `reply_all_message`, or `forward_message`, sending is stopped and the created draft and completed attachments remain in Drafts (`success=false` with `draft_id` and `web_link`).
  `add_attachment_to_draft` similarly returns `success=false` with partial progress (`attachments`, `count`) if a file fails.
  Check Drafts before retrying to avoid duplicate attachments.
- `sent=true` means Microsoft Graph accepted the send request, not confirmed delivery.
  Timeouts during creation or sending can leave the outcome unknown (`sent=false` with details in `error`), so check Drafts or Sent Items before retrying.
- `draft_id` is the created draft ID (which may no longer resolve after sending), and `web_link` is intended for reviewing an unsent draft.

### Calendar

- A standard calendar flow starts with `list_calendars`, followed by `list_events`, `search_events`, or `create_event`.
- Use `list_calendar_groups` to find groups such as *People's calendars* and pass `calendar_group_id` to `list_calendars`, `list_events`, `search_events`, or `get_schedule` to inspect grouped or shared calendars, subject to sharing permissions.
- `list_events` and `search_events` include `location` and `online_meeting_url` (and `is_online_meeting`) when present.
  Both tools also report per-calendar failures in `errors` when a group contains unreadable calendars while still returning events from accessible calendars.
- `get_schedule` checks free/busy availability by `emails` and/or `calendar_group_id` and is [unavailable for personal Microsoft accounts](https://learn.microsoft.com/en-us/graph/api/calendar-getschedule?view=graph-rest-1.0).

## Output variables

Use `success` (boolean) and `error` (string, empty on success) to branch in workflows, and the typed variables below to pass results to later nodes.
Tools also return text, JSON, or files depending on the operation and its result.
For `list_events` and `search_events`, check `errors` for individual calendar failures even when `success=true`.
For `download_attachment`, check `downloaded` before using a file: an attachment without downloadable file content can return `success=true` with `downloaded=false`.

| Tool | Output variables (besides `success`, `error`) |
|---|---|
| `list_messages` | `messages`, `count` |
| `get_message` | `message_id`, `conversation_id`, `subject`, `from_name`, `from_address`, `to`, `cc`, `received_datetime`, `body`, `body_type`, `web_link`, `attachment_ids`, `attachment_names` |
| `download_attachment` | `file_name`, `content_type`, `size`, `downloaded` |
| `send_message` | `subject`, `to`, `attachment_count` |
| `send_draft` | `draft_id`, `subject` |
| `draft_email` | `draft_id`, `subject`, `conversation_id`, `web_link` |
| `reply_message`, `reply_all_message`, `forward_message` | `draft_id`, `subject`, `to`, `cc`, `conversation_id`, `web_link`, `sent` |
| `list_draft_emails` | `drafts`, `count` |
| `add_attachment_to_draft` | `attachments`, `count` |
| `prioritize_email` | `message_id`, `importance` |
| `flag_email` | `message_id`, `flag_status` |
| `list_calendar_groups` | `calendar_groups`, `count` |
| `list_calendars` | `calendars`, `count` |
| `list_events`, `search_events` | `events`, `count`, `errors` |
| `get_schedule` | `schedules`, `busy_people`, `count` |
| `create_event`, `get_event`, `update_event` | `event_id`, `subject`, `start`, `end`, `time_zone`, `location`, `web_link`, `online_meeting_url` |
| `delete_event` | `event_id` |
| `outlook_sign_out` | `signed_out` |

## Sessions, security, and privacy

- In **Each user signs in** mode, session isolation depends on trustworthy Dify user identities (`user_id`).
  Public web apps without login assign a separate anonymous identity per browser and cookie state, while Service API callers must derive a stable `user` value from an authenticated backend identity (never use editable URL parameters to pass user IDs).
- Per-user tokens are stored encrypted in plugin storage (keyed by client ID and user ID, encrypted with a key derived from the client secret) and are not included in tool outputs.
- Rotating the client secret invalidates stored per-user tokens and requires users to sign in again.
- Tell users to open only sign-in links they requested themselves, because signing in via another person's link connects their mailbox to that person's chat (the callback page includes a warning and a cancel option).
- Tool operations send inputs to Microsoft Graph, retrieved mail or calendar data enters the Dify app, and files from `download_attachment` follow your Dify instance's file access settings.
  See [PRIVACY.md](PRIVACY.md) for details.

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| `AADSTS50011` redirect URI mismatch | Add the exact redirect URI (for **Each user signs in**, the `https://.../outlook/callback` endpoint URL) under **Authentication** > **Web** in Entra. |
| `AADSTS7000215` or invalid client secret | Use the client secret **Value** (not Secret ID) and verify it has not expired. |
| `OAuth credential ... could not be refreshed` | The OAuth sign-in expired or was revoked; re-authorize the OAuth credential in Dify or switch credentials. |
| `outlook_sign_out` reports a workspace-shared credential | The agent is using an OAuth or Service Principal credential; select the **Each user signs in** credential instead. |
| Users are prompted to sign in again across browsers or calls | The Dify user identity changed (new anonymous browser/cookies or inconsistent Service API `user` value); use a stable authenticated user identity. |
| Endpoint URL shows `http://localhost/...` | Set `ENDPOINT_URL_TEMPLATE=https://<your-dify-domain>/e/{hook_id}` in `docker/.env` and restart the API service. |
| Service Principal returns `403` or `404` for a mailbox | For `403`, verify Graph application permissions, admin consent, and any Exchange access/RBAC rules; for `404`, confirm the target address is a valid Exchange Online mailbox in the tenant. |
