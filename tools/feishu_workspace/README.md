# Feishu / Lark

Docs, Wiki, messages, calendar, tasks, Base and Sheets for Dify, calling the official Feishu / Lark Open Platform
directly. Each chat user can sign in with their own Feishu account, so the tools act as that person with that person's permissions.

## Credential modes

| Mode | Who the tools act as | Needs |
|---|---|---|
| **Each user signs in** (default) | The chat user, after signing in once via a link the agent gives them | App ID, App Secret, Sign-in Callback URL, user token scopes |
| **App identity** | The app's bot | App ID, App Secret, tenant token scopes, bot added to chats / docs shared with the app |
| **OAuth** (Dify console) | The one account that authorized in the console | App ID, App Secret |

## Setup

1. In the [Feishu developer console](https://open.feishu.cn/app) (Lark: [open.larksuite.com/app](https://open.larksuite.com/app)), click **Create Custom App**.

   ![Create a custom app](_assets/feishu-create-app.png)

2. Enter a name, description and icon, then click **Create**.

   ![Create custom app form](_assets/feishu-create-app-form.png)

3. Open **Credentials & Basic Info** and copy the **App ID** and **App Secret**.

   ![App ID and App Secret](_assets/feishu-credentials.png)

4. Open **Permissions & Scopes > Add permission scopes to app > User token scopes** and enable:
   `offline_access docx:document docs:document.content:read drive:drive search:docs:read wiki:wiki im:message im:message.send_as_user im:chat:readonly search:message im:message.p2p_msg:get_as_user im:message.group_msg:get_as_user contact:user.basic_profile:readonly calendar:calendar task:task:read task:task:write bitable:app sheets:spreadsheet`
   Only need some tools? Enable just their scopes and list them in the credential's **Scopes** field (also available for OAuth).
   (for "App identity", enable the same scopes under **Tenant token scopes** and add the bot feature).

   ![User token scopes](_assets/feishu-scopes-user-identity.png)

   ![Enabled scopes](_assets/feishu-scopes-list.png)

5. In Dify, open the plugin > **Endpoints** > **+**, create the **Feishu sign-in** endpoint and copy its `.../feishu/callback` URL.
   In the developer console, open **Security Settings > Redirect URLs** and add that URL.

   ![Redirect URLs](_assets/feishu-redirect-url.png)

6. Open **Version Management & Release**, create a version and release it. Scopes and redirect URLs take effect only after
   the release (your organization's admin may need to approve it).

   ![Create and release a version](_assets/feishu-publish-version.png)

7. In Dify, open the plugin > **Add authorization**: mode *Each user signs in*, region, App ID, App Secret and the
   Sign-in Callback URL from step 5. Add the tools to an Agent: the first time a user needs Feishu, the agent replies
   with a sign-in link.

## Tools

Current user, sign out · search documents, create document, read document, append to document ·
list wiki spaces, list wiki nodes · list chats, list messages, new messages, chat context, send message · list events, create event ·
list tasks, create task · search Base records, create Base record · read / write Sheet range.

### New Messages and Chat Context

*New Messages* returns every message the signed-in person can see in a time window, in direct chats and groups, oldest
first, with sender and chat names and whether the message mentions them. It uses the message search API with an empty
keyword (`search:message`), reads each message (`im:message` plus `im:message.p2p_msg:get_as_user` /
`im:message.group_msg:get_as_user`) and looks up names (`contact:user.basic_profile:readonly`). Poll it from a scheduled
workflow to react to new Feishu messages. *Chat Context* reads the messages around a point in one chat or topic. Both
act as a person, so they need the *Each user signs in* or OAuth credential.

## Privacy

See [PRIVACY.md](PRIVACY.md). The plugin talks only to the official Feishu / Lark Open Platform.
