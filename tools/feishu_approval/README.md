# Feishu Approval

Submit, follow and decide Feishu approvals from Dify: read an approval form, submit a request, list your pending
tasks, approve, reject or transfer them, and withdraw your own requests.

## Tools
- Get Approval Form: an approval definition and its form fields.
- Create Approval Request: submit a request (as the signed-in user).
- Get Approval Request / List Approval Requests: status, form and progress; your submitted requests.
- List Approval Tasks: waiting for you, done, submitted by you, CC.
- Approve / Reject / Transfer: decide a pending task.
- Withdraw Approval Request: withdraw a request you submitted.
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

## Authorization
Required scopes: `approval:approval` for both the **tenant token** and the **user token**, plus `offline_access`
for the user token.

- **API Key, mode "Each user signs in"** (recommended for chat agents): every chat user acts as themselves. The first
  time a user needs approvals, the tool answers with a sign-in link. Create the plugin's **Feishu sign-in** endpoint
  (plugin details > Endpoints), add its `.../feishu/callback` URL to the app's **Security Settings > Redirect URLs**,
  and paste it into the credential. Submitting a request and reading a form use the app's token with the signed-in
  user as the applicant; everything else uses the user's own token.
- **API Key, mode "App identity"**: the app acts; tools that act for a person take that person's open_id (`ou_...`)
  in the *Act for* field. For admins and automations.
- **OAuth**: the person who authorized in the Dify console acts. Add
  `<your Dify console API URL>/console/api/oauth/plugin/langgenius/feishu_approval/feishu_approval/tool/callback` to
  the app's Redirect URLs. Reading a form and submitting a request are not available with OAuth (they need the app's
  token); use one of the API Key modes for those.

## Connection
The plugin calls the official Feishu Open Platform (`https://open.feishu.cn`) directly; no relay service is used.

## Privacy
See [PRIVACY.md](PRIVACY.md).
