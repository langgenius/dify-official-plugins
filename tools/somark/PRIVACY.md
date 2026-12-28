# Privacy Policy

This policy explains what the SoMark plugin for Dify handles, where it goes and where it is kept.

## What the plugin handles

- **Files you parse**: the content, name and type of the file given to the SoMark Document Parser tool, and the options you chose. The file may contain personal data; you decide what to send.
- **Credentials**: the API Key you enter, or the access and refresh tokens SoMark issues when you use the Authorize button.
- **Authorization details** (Authorize button only): your SoMark account label, the ID and name of the project you chose, the authorization's ID and its expiry time.
- **Usage data** (SoMark Usage tool only): the project ID and dates you enter, and the answer from SoMark: remaining pages, and the names, IDs and used pages of the projects in your account.

The plugin has no analytics or tracking.

## How it is used

Files and options are used to parse the document and return the result to Dify. Credentials are used to authenticate requests, and usage data to answer the usage query. The plugin uses none of it for any other purpose.

## Where it goes

Data is sent only to the one service you select in the plugin settings:

| Service | Address | Privacy policy |
| :--- | :--- | :--- |
| SoMark API, China site | `somark.cn` | <https://docs.somark.cn/privacy-policy> |
| SoMark API, International site | `somark.ai` | <https://somark.ai/privacy-policy> |
| OXR Free API | `free-oxr.somark.cn` | <https://docs.somark.cn/privacy-policy> |
| Private deployment | the address you enter | set by the operator of that deployment |

- The SoMark API and the OXR Free API are always called over HTTPS. A private deployment uses the protocol of the address you enter.
- The OXR Free API never receives an API Key or token.
- When you press Authorize, the plugin also sends the chosen SoMark site your Dify's callback address, a random state value and the device name `Dify`, so that the site can send your browser back to Dify.

## Where it is kept

- **In Dify**: API Keys, tokens and authorization details are kept by Dify's credential management. Results and run logs are kept by Dify under its own settings. Log entries of the plugin can contain the service address, task ID, status, file name, file size and error messages, never your API Key or tokens.
- **In the plugin**: the plugin saves nothing itself. While an authorization is in progress, its one-time code is held in memory for at most 5 minutes.
- **At SoMark**: files, results and account data are kept under the SoMark privacy policies linked above. With the image format `URL`, results contain links to images hosted by the service.

## Your choices

- Delete the SoMark credential in Dify to remove the stored API Key or tokens.
- Revoke an authorization in the SoMark workbench. It ends by itself after at most 30 days.
- To access, correct or delete data held by SoMark, contact SoMark as described below.
- Use a private deployment if documents must stay on your own infrastructure.

## Contact

- China site and OXR Free API: <support.somark@soulcode.cn>
- International site: <support@somark.ai>

Last updated: 2026-12-28
