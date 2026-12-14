## Privacy Policy

### Data Collection

This plugin connects Dify to Lark. It needs the App ID and App Secret of a Lark custom app (stored by Dify
as encrypted plugin credentials) and, depending on the credential mode:

- **App identity**: no personal data is collected by the plugin; the tools act as the app.
- **Each user signs in**: for every Dify user who signs in, the plugin keeps that user's Lark access and refresh
  token in the plugin's storage inside your Dify, encrypted with a key derived from the App Secret. A pending sign-in
  (random state, PKCE verifier, authorization code) is kept for at most 15 minutes.
- **OAuth**: Dify stores the access and refresh token of the account that authorized, as an encrypted credential.

The tools process the inputs you or the agent give them (document IDs, text, table records, event details, ...)
only to perform the requested operation.

### Data Usage

Inputs are sent only to the official Lark Open Platform (open.larksuite.com) and the results are returned to Dify. No other
service, proxy or relay is contacted, and no data is sent to the plugin author. Tokens and secrets never appear in
tool output. Lark's privacy policy applies to the data you read or write: https://www.larksuite.com/en_us/privacy-policy

### Data Retention

The plugin itself stores nothing beyond the per-user tokens described above. A user removes their own token with the
*Sign out* tool; rotating the App Secret invalidates every stored token; uninstalling the plugin deletes its storage.

### Contact

For privacy questions about this plugin, open an issue at https://github.com/langgenius/dify-official-plugins.
