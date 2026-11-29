# Lark Base

Lark base, requires these app (tenant token) permissions: bitable:app, wiki:wiki:readonly (only for wiki links).

## Features
- Delete Tables: Batch Delete Data Tables from Multidimensional Table.
- List Tables: Get All Data Tables under Multidimensional Table.
- Create Base: Create Multidimensional Table in Specified Directory.
- Add Records: Add Multiple Records to Multidimensional Table.
- Search Records: Query records in a multidimensional table, up to 500 rows per query.
- Delete Records: Delete Multiple Records from Multidimensional Table.
- Create Table: Add a Data Table to Multidimensional Table.
- Read Records: Batch Retrieve Records from Multidimensional Table.

## Setup
1. Install this plugin from the Dify Marketplace.
2. Prepare the required credentials: APP ID, APP Secret.
3. Add the credentials in the plugin settings.
4. Save the configuration.

## Usage
Add the Lark Base tools to an agent or workflow, fill in the required inputs, and run the node to call the upstream service.

## Authorization
Three kinds of credentials can be added in the plugin settings:

- **API Key, mode "App identity"** (the default): the tools act as the app (bot) with a tenant_access_token, and can only reach what the app was given access to. Enable the app (tenant token) permissions listed above.
- **API Key, mode "Each user signs in"**: every chat user acts as themselves. The first time a user needs Lark, the tool answers with a sign-in link; after signing in, the tools use that user's own token (kept encrypted in the plugin's storage, refreshed automatically). Setup:
  1. Enable the **user token** scopes shown in the credential's *User token scopes* field (plus `offline_access`) for your app, and release a new app version.
  2. In Dify, open the plugin > **Endpoints** > **+** and create the **Lark sign-in** endpoint; copy its `.../lark/callback` URL.
  3. Add that URL to the app's **Security Settings > Redirect URLs**, and paste it into the credential's *Sign-in Callback URL*.
  The *Sign out* tool lets a user disconnect their account (for example to switch accounts).
- **OAuth**: the tools act as the Lark user who authorized, with that person's own permissions.
  1. In the Lark developer console (https://open.larksuite.com/app), open your custom app and enable these **user token** scopes: `offline_access bitable:app wiki:wiki`. Release a new app version.
  2. Under **Security Settings > Redirect URLs**, add Dify's callback URL for this plugin: `<your Dify console API URL>/console/api/oauth/plugin/langgenius/lark_base/lark_base/tool/callback`.
  3. In Dify, open the plugin, choose **OAuth**, enter the app's App ID and App Secret as the OAuth client, then authorize with your Lark account.

  With OAuth, people (task members, event attendees) are given by open_id (`ou_...`); looking them up by email or mobile number needs the App ID / App Secret credential.

## Connection
Since 1.0.0 the plugin calls the official Lark Open Platform (`https://open.larksuite.com`) directly with the app's tenant_access_token. Earlier versions sent the App ID, App Secret and every request through a relay service; that relay is gone. Results now follow the Open Platform's own response format. Times written as `2006-01-02 15:04:05` are read in UTC; add an offset (e.g. `2026-11-20T10:00:00+09:00`) for another zone.

## Privacy
This plugin sends the inputs required by the selected operation only to the Lark Open Platform (`open.larksuite.com`). Review Lark's privacy policy before use.
