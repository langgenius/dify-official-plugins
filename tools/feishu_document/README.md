# Feishu Cloud Document

Feishu cloud document, requires these app (tenant token) permissions: docx:document, drive:drive (document links, folders, comments, sharing, import and export), search:docs:read (search), wiki:wiki:readonly (only for wiki links).

## Features
- Search Documents: find Feishu documents and wiki pages by keyword (titles and body text), with the matching snippet. Can be limited to cloud docs or wiki, to given wiki spaces or folders, or to titles, and sorted by edit / open / create time. Keep the keyword to 30 characters or fewer.
- List Folder: list the files in a Drive folder (or the root of My Space).
- Get Document Info: title, link, owner and last change of a document.
- Create Document: create a document, optionally with Markdown content.
- Get Document Content: read a document as Markdown or plain text.
- Write Document: add Markdown at the start or end of a document.
- Insert Content: add Markdown under a given heading.
- Replace Text: replace a word or phrase everywhere in a document.
- Delete Content: remove a heading with its section, or specific blocks.
- List Document Blocks: list the blocks of a document.
- List Comments / Add Comment: read and add document comments.
- Share Document: give a person or a group chat view, edit or full access.
- Export Document: export to Word (.docx) or PDF.
- Import Document: turn a .docx, .doc, .md, .txt or .html file into a document.
- Sign out: forget your own sign-in ("Each user signs in" mode).

## Setup

1. In the [Feishu developer console](https://open.feishu.cn/app), click **Create Custom App**.

   ![Create a custom app](_assets/feishu-create-app.png)

2. Enter a name, description and icon, then click **Create**.

   ![Create custom app form](_assets/feishu-create-app-form.png)

3. Open **Credentials & Basic Info** and copy the **App ID** and **App Secret**.

   ![App ID and App Secret](_assets/feishu-credentials.png)

4. Open **Permissions & Scopes > Add permission scopes to app** and enable the scopes listed under *Authorization* below:
   **User token scopes** for "Each user signs in" and OAuth, **Tenant token scopes** for "App identity".

   ![User token scopes](_assets/feishu-scopes-user-identity.png)

   ![Enabled scopes](_assets/feishu-scopes-list.png)

5. For "Each user signs in" or OAuth, open **Security Settings > Redirect URLs** and add the callback URL (see *Authorization*).

   ![Redirect URLs](_assets/feishu-redirect-url.png)

6. Open **Version Management & Release**, create a version and release it. Scopes and redirect URLs take effect only after
   the release (your organization's admin may need to approve it).

   ![Create and release a version](_assets/feishu-publish-version.png)

7. In Dify, open the plugin and add a credential as described under *Authorization*.

## Usage
Add the Feishu Cloud Document tools to an agent or workflow, fill in the required inputs, and run the node to call the upstream service.

## Authorization
Three kinds of credentials can be added in the plugin settings:

- **API Key, mode "App identity"** (the default): the tools act as the app (bot) with a tenant_access_token, and can only reach what the app was given access to. Enable the app (tenant token) permissions listed above.
- **API Key, mode "Each user signs in"**: every chat user acts as themselves. The first time a user needs Feishu, the tool answers with a sign-in link; after signing in, the tools use that user's own token (kept encrypted in the plugin's storage, refreshed automatically). Setup:
  1. Enable the **user token** scopes shown in the credential's *User token scopes* field (plus `offline_access`) for your app, and release a new app version.
  2. In Dify, open the plugin > **Endpoints** > **+** and create the **Feishu sign-in** endpoint; copy its `.../feishu/callback` URL.
  3. Add that URL to the app's **Security Settings > Redirect URLs**, and paste it into the credential's *Sign-in Callback URL*.
  The *Sign out* tool lets a user disconnect their account (for example to switch accounts).
- **OAuth**: the tools act as the Feishu user who authorized, with that person's own permissions.
  1. In the Feishu developer console (https://open.feishu.cn/app), open your custom app and enable these **user token** scopes: `offline_access docx:document docs:document.content:read drive:drive wiki:wiki`. Release a new app version.
  2. Under **Security Settings > Redirect URLs**, add Dify's callback URL for this plugin: `<your Dify console API URL>/console/api/oauth/plugin/langgenius/feishu_document/feishu_document/tool/callback`.
  3. In Dify, open the plugin, choose **OAuth**, enter the app's App ID and App Secret as the OAuth client, then authorize with your Feishu account.

  With OAuth, people (task members, event attendees) are given by open_id (`ou_...`); looking them up by email or mobile number needs the App ID / App Secret credential.

## Connection
Since 1.0.0 the plugin calls the official Feishu Open Platform (`https://open.feishu.cn`) directly with the app's tenant_access_token. Earlier versions sent the App ID, App Secret and every request through a relay service; that relay and the **API Base URL** setting are gone. Results now follow the Open Platform's own response format. Times written as `2006-01-02 15:04:05` are read in Asia/Shanghai (UTC+8); add an offset (e.g. `2026-11-20T10:00:00+09:00`) for another zone.

## Privacy
This plugin sends the inputs required by the selected operation only to the Feishu Open Platform (`open.feishu.cn`). Review Feishu's privacy policy before use.
