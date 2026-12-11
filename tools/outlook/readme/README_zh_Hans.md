# Outlook

[English](../README.md) | 简体中文 | [日本語](README_ja_JP.md)

通过 Microsoft Graph 将 Microsoft Outlook 集成到 Dify，用于读取、起草、发送、回复、转发和整理邮件，以及管理日历事件和忙闲状态。

**版本：** 1.1.0 | **最低 Dify 版本：** 1.7.0

## 授权模式

| 模式 | 访问的邮箱 | 适用场景 | 工具 `Mailbox` 参数 |
|---|---|---|---|
| **OAuth** | 在 Dify 控制台连接的 Microsoft 账号，供该凭据的所有用户共用 | 面向单个固定邮箱的工作流或应用 | 不支持 |
| **Service Principal** | 管理员配置的邮箱（`Default Mailbox` 或工具 `Mailbox`），以应用身份访问 | 面向组织或共享邮箱的自动化工作流 | 支持（节点表单字段） |
| **每个用户自己登录** | 每位对话用户通过个人登录访问自己的 Microsoft 邮箱 | 多用户对话 Agent | 不支持 |

插件上可同时配置多个凭据。
每个 Agent 或工作流节点可自行选择使用哪个凭据。

## 工具列表

| 类别 | 工具（`ID`） | 用途 |
|---|---|---|
| 邮件 | **List Messages**（`list_messages`）、**Get Message**（`get_message`） | 列出收件箱或指定文件夹邮件，获取邮件完整详情与附件 ID |
| 邮件 | **Download Attachment**（`download_attachment`） | 将邮件中的文件附件下载到 Dify |
| 邮件 | **Send Message**（`send_message`） | 直接发送纯文本新邮件，可选附带小文件 |
| 邮件 | **Draft Email**（`draft_email`）、**List Draft Emails**（`list_draft_emails`） | 创建新邮件草稿并列出已有草稿 |
| 邮件 | **Add Attachment to Draft**（`add_attachment_to_draft`）、**Send Draft**（`send_draft`） | 向未发送的草稿添加附件并发送草稿 |
| 邮件 | **Reply**（`reply_message`）、**Reply All**（`reply_all_message`）、**Forward**（`forward_message`） | 创建原生回复或转发草稿（可选立即发送及添加附件） |
| 邮件 | **Prioritize Email**（`prioritize_email`）、**Flag Email**（`flag_email`） | 设置邮件重要性或后续跟进标记状态 |
| 日历 | **List Calendar Groups**（`list_calendar_groups`）、**List Calendars**（`list_calendars`） | 获取日历组（如共享日历所在组）并列出日历 |
| 日历 | **List Events**（`list_events`）、**Search Events**（`search_events`） | 列出日历事件，或按关键词和日期范围搜索 |
| 日历 | **Get Schedule (Free/Busy)**（`get_schedule`） | 按邮箱或日历组查询忙闲状态 |
| 日历 | **Create Event**（`create_event`）、**Get Event**（`get_event`）、**Update Event**（`update_event`）、**Delete Event**（`delete_event`） | 创建、查看、更新和删除日历事件 |
| 账号 | **Sign Out of Outlook**（`outlook_sign_out`） | 在**每个用户自己登录**模式下清除当前用户保存的登录状态 |

## 第 1 步：在 Microsoft Entra ID 中注册应用

所有模式都需要一个 Microsoft Entra ID 应用注册。
门户操作详情请参阅 [Microsoft 应用注册快速入门](https://learn.microsoft.com/en-us/entra/identity-platform/quickstart-register-app)。

1. 在 Microsoft Entra 管理中心创建新的应用注册。
   根据受众选择账户类型：仅供单个组织使用时选单租户；若计划使用 `common` 或个人 Microsoft 账号，需选择兼容的多租户或个人账号注册类型。
2. 在 **Overview** 页面复制 **Application (client) ID** 和 **Directory (tenant) ID**。
3. 在 **API permissions** > **Add a permission** > **Microsoft Graph** 中，添加所选模式需要的权限：

   | 权限 | 类型 | 所需模式 |
   |---|---|---|
   | `Mail.Read`、`Mail.ReadWrite`、`Mail.Send`、`Calendars.ReadWrite`、`Calendars.Read.Shared`、`offline_access` | 委托权限（Delegated） | OAuth、每个用户自己登录 |
   | `Mail.ReadWrite`、`Mail.Send`、`Calendars.ReadWrite` | 应用程序权限（Application） | Service Principal |

4. 按需授予管理员同意。
   Service Principal 必须授予管理员同意；在组织环境中使用委托模式时，也应授予管理员同意，以避免普通用户被同意策略拦截。
   组织策略或个人账号仍可能触发身份验证或同意提示。
5. 在 **Certificates & secrets** > **Client secrets** 中新建密钥，并立即复制其 **Value**（不要复制 **Secret ID**）。

   ![复制客户端密钥的 Value](../_assets/entra-client-secret.png)

6. 所有模式均提供 **Microsoft Cloud** 设置（`Global`、`US Government`、`US Government DoD` 或世纪互联运营的 `China`），用于同时切换登录域名和 Microsoft Graph 端点。

## 第 2 步：在 Dify 中配置授权模式

### OAuth

1. 在 Dify 中打开 **插件** > **Outlook**，点击 **Add OAuth** 旁的设置图标。
2. 复制弹窗中显示的重定向 URI，并将其添加到 Entra 应用注册的 **Authentication** > **Add Redirect URI** > **Web** 中。
3. 填写 **Client ID**、**Client Secret** 和 **Tenant ID**（仅在使用兼容的多租户或个人账号注册时留空或填 `common`），选择 **Microsoft Cloud** 并保存。

   ![OAuth 客户端设置](../_assets/dify-oauth-client-settings.png)

4. 点击 **Add OAuth**，使用要由工具共用的 Microsoft 账号登录。

### Service Principal

1. 确认应用已具备第 1 步中的 Graph **应用程序**权限并已授予管理员同意。
   由于 Microsoft Graph 应用程序授权与 Exchange RBAC 授权是叠加关系，仅配置按范围限制的 Exchange RBAC 分配并不会缩小已有的全租户 Entra 应用程序授权。
   需要限制到特定邮箱范围的管理员，应按照微软完整的 [Exchange Online 应用程序 RBAC](https://learn.microsoft.com/en-us/exchange/permissions-exo/application-rbac) 流程操作，包括移除或替换冲突的无范围授权。
2. 在 Dify 中打开 **插件** > **Outlook** > **Add API Key**，选择 **Service Principal**，填写 **Tenant ID**（您的目录 ID，不能填 `common`）、**Client ID**、**Client Secret**、**Default Mailbox**（例如 `support@contoso.com`）和 **Microsoft Cloud**。
3. 保存时，插件会获取应用令牌并读取默认邮箱的收件箱以验证权限。
4. 若需为某个 Agent 工具或工作流节点覆盖默认邮箱，请在该工具的配置表单中填写 **Mailbox**。

### 每个用户自己登录

1. 在 **插件** > **Outlook** > **ENDPOINTS** 中点击 **+**，输入名称并保存，然后复制生成的公网 HTTPS `.../outlook/callback` 地址。

   ![复制 Endpoint 回调地址](../_assets/dify-endpoint-url.png)

   如果自部署的 Dify 显示 `http://localhost/...`，请在 `docker/.env` 中设置 `ENDPOINT_URL_TEMPLATE=https://<your-dify-domain>/e/{hook_id}`，并使用正确的部署配置重启 API 服务（`docker compose up -d api`），让 Dify 生成公网 HTTPS 回调地址。
2. 在 Entra 应用注册中打开 **Authentication** > **Add Redirect URI** > **Web**，添加该完全一致的 `https://.../outlook/callback` 地址。
3. 在 Dify **插件** > **Outlook** > **Add API Key** 中，将 **Mode** 设为 **Each user signs in**，填写 **Tenant ID**（建议填写以限制仅本目录账号登录）、**Client ID**、**Client Secret**、**Sign-in Callback URL** 和 **Microsoft Cloud**，并将 **Default Mailbox** 留空。

   ![每个用户自己登录的授权表单](../_assets/dify-per-user-form-bottom.png)

4. 将 **Outlook** 工具（包含 `outlook_sign_out`）添加到 Agent，并在 Outlook 凭据菜单中选择此凭据，而非 OAuth 或 Service Principal 凭据。

   ![在 Agent 中选择按用户登录的凭据](../_assets/agent-credential.png)

5. 在 Agent 提示词中加入如下指令：

   ```
   你可以使用 Outlook 工具访问当前用户自己的邮箱和日历。
   - 如果工具返回登录链接，请将原始链接完整提供给用户，请用户登录后返回对话，并在用户回复后重新调用同一工具。
   - 默认创建草稿，只有用户明确要求发送时才发送。
   - 如实报告工具错误，不要编造邮件或日历数据。
   - 用户要求退出登录或切换账号时，调用 outlook_sign_out。
   ```

6. 首次使用时，工具会返回一个有效期为 15 分钟的登录链接。
   用户应在完成登录后尽快返回对话（约 10 分钟内），以便在授权码过期前完成兑换。
   若授权码在兑换前过期，重新调用工具会生成一个新的 15 分钟链接。

## 使用说明

### 读取邮件与撰写新邮件

- 使用 `list_messages` 查找邮件，再将邮件 ID 传给 `get_message` 获取正文和附件 ID。
  将邮件 ID 和附件 ID 传给 `download_attachment` 即可下载文件。
- 撰写新邮件时，先使用 `draft_email`，按需通过 `add_attachment_to_draft` 添加文件，审核后将同一 `draft_id` 传给 `send_draft`。
  使用 `list_draft_emails` 可查找已有草稿。
- 需要立即发送新邮件时，使用 `send_message`。

### 回复、全部回复与转发

- `reply_message` 和 `reply_all_message` 必填 `message_id` 和 `comment`。
  Outlook 会选择回复收件人，并保留原会话和原邮件引用内容。
- `forward_message` 必填 `message_id`、`to_recipients` 和 `comment`，并通过 Outlook 保留原邮件正文和原有附件。
- `comment` 中仅填写新增的回复或转发正文。
  `body_type` 默认为 `text`（转义 HTML 并保留换行），也可设为 `html`。
- `send` 默认为 `false`，先创建草稿并返回 `draft_id` 和 `web_link` 供审核，确认后再调用 `send_draft`。
  对于处理不可信来信的工作流，请固定 `send=false`，并在审核后再调用 `send_draft`。
- `additional_to` 和 `additional_cc` 支持逗号分隔的邮箱地址，保留原有 To/Cc 分组并在忽略大小写后跳过重复地址。
- 对于 `reply_message`、`reply_all_message`、`forward_message` 和 `add_attachment_to_draft`，在 Global 和 China 云中单个新附件最大支持 25 MiB，而 US Government 和 US Government DoD 云仅接受小于 3 MiB 的新文件。
  `send_message` 不支持大文件上传，请保持附件总大小较小（几 MB 以内）或改用草稿流程。
  租户邮件总大小限制以及[微软上传会话对共享或委托邮箱的限制](https://learn.microsoft.com/en-us/graph/api/attachment-createuploadsession?view=graph-rest-1.0)仍然适用。
- 如果在 `reply_message`、`reply_all_message` 或 `forward_message` 中更新收件人或上传附件失败，工具会停止发送，已创建的草稿和已上传成功的附件会保留在草稿箱中（返回 `success=false` 及 `draft_id`、`web_link`）。
  `add_attachment_to_draft` 在某个文件失败时同样会返回 `success=false` 及已完成部分的 `attachments` 和 `count`。
  重试前请先检查草稿箱，避免重复添加附件。
- `sent=true` 表示 Microsoft Graph 已受理发送请求，不代表邮件已确认送达。
  创建草稿或发送过程中若发生超时，结果可能处于未知状态（`sent=false` 且 `error` 中包含详情），重试前请先检查草稿箱或已发送邮件。
- `draft_id` 为创建草稿时返回的 ID（发送后可能不再有效），`web_link` 用于在发送前审核未发送的草稿。

### 日历

- 常规日历流程通常先调用 `list_calendars`，再调用 `list_events`、`search_events` 或 `create_event`。
- 可通过 `list_calendar_groups` 查找例如 *People's calendars* 等日历组，并将 `calendar_group_id` 传给 `list_calendars`、`list_events`、`search_events` 或 `get_schedule` 来查看分组或共享日历（受共享权限限制）。
- `list_events` 和 `search_events` 会在有数据时返回 `location` 和 `online_meeting_url`（以及 `is_online_meeting`）。
  当组内存在无法读取的日历时，这两个工具仍会返回可读日历的事件，并在 `errors` 中报告各日历的错误信息。
- `get_schedule` 按 `emails` 和/或 `calendar_group_id` 查询忙闲状态，且[不支持个人 Microsoft 账号](https://learn.microsoft.com/en-us/graph/api/calendar-getschedule?view=graph-rest-1.0)。

## 输出变量

在工作流中，可通过 `success`（布尔值）和 `error`（字符串，成功时为空）判断分支，并使用下表中的类型化变量向后续节点传递结果。
工具还会根据操作和结果返回文本、JSON 或文件。
对于 `list_events` 和 `search_events`，即使 `success=true`，也应检查 `errors` 中是否存在单个日历的读取错误。
对于 `download_attachment`，使用文件前应检查 `downloaded`：没有可下载文件内容的附件可能返回 `success=true` 和 `downloaded=false`。

| 工具 | 输出变量（除 `success`、`error` 外） |
|---|---|
| `list_messages` | `messages`、`count` |
| `get_message` | `message_id`、`conversation_id`、`subject`、`from_name`、`from_address`、`to`、`cc`、`received_datetime`、`body`、`body_type`、`web_link`、`attachment_ids`、`attachment_names` |
| `download_attachment` | `file_name`、`content_type`、`size`、`downloaded` |
| `send_message` | `subject`、`to`、`attachment_count` |
| `send_draft` | `draft_id`、`subject` |
| `draft_email` | `draft_id`、`subject`、`conversation_id`、`web_link` |
| `reply_message`、`reply_all_message`、`forward_message` | `draft_id`、`subject`、`to`、`cc`、`conversation_id`、`web_link`、`sent` |
| `list_draft_emails` | `drafts`、`count` |
| `add_attachment_to_draft` | `attachments`、`count` |
| `prioritize_email` | `message_id`、`importance` |
| `flag_email` | `message_id`、`flag_status` |
| `list_calendar_groups` | `calendar_groups`、`count` |
| `list_calendars` | `calendars`、`count` |
| `list_events`、`search_events` | `events`、`count`、`errors` |
| `get_schedule` | `schedules`、`busy_people`、`count` |
| `create_event`、`get_event`、`update_event` | `event_id`、`subject`、`start`、`end`、`time_zone`、`location`、`web_link`、`online_meeting_url` |
| `delete_event` | `event_id` |
| `outlook_sign_out` | `signed_out` |

## 会话、安全与隐私

- 在**每个用户自己登录**模式下，会话隔离依赖可信的 Dify 用户身份（`user_id`）。
  无需登录的公开 Web 应用会按浏览器和 Cookie 状态分配不同的匿名身份，而通过 Service API 调用时必须由经过身份验证的后端生成稳定的 `user` 值（切勿使用可编辑的 URL 参数传递用户 ID）。
- 每个用户的令牌会加密存储在插件存储中（按客户端 ID 和用户 ID 索引，并使用由客户端密钥派生的密钥加密），且不会包含在工具返回结果中。
- 轮换客户端密钥会使已保存的用户令牌失效，所有用户都需要重新登录。
- 请提醒用户只打开自己请求生成的登录链接，因为通过他人链接登录会将自己的邮箱绑定到对方的对话中（回调页面会显示提示并提供取消选项）。
- 工具操作会将输入参数发送至 Microsoft Graph，读取到的邮件或日历数据会进入 Dify 应用上下文，通过 `download_attachment` 下载的文件遵循您 Dify 实例的文件访问设置。
  详情请参阅 [PRIVACY.md](../PRIVACY.md)。

## 故障排查

| 现象 | 原因与处理方式 |
|---|---|
| `AADSTS50011` 重定向 URI 不匹配 | 在 Entra 的 **Authentication** > **Web** 中添加完全一致的重定向 URI（**每个用户自己登录**模式需填写 `https://.../outlook/callback` 端点地址）。 |
| `AADSTS7000215` 或客户端密钥无效 | 请填写客户端密钥的 **Value**（而非 Secret ID），并确认密钥未过期。 |
| `OAuth credential ... could not be refreshed` | OAuth 登录已过期或被撤销；请在 Dify 中重新授权该 OAuth 凭据或切换凭据。 |
| `outlook_sign_out` 提示凭据由工作区共用 | Agent 当前使用的是 OAuth 或 Service Principal 凭据；请改选**每个用户自己登录**凭据。 |
| 跨浏览器或不同调用中用户被要求重新登录 | Dify 用户身份发生了变化（新的匿名浏览器/Cookie 或 Service API 传入了不一致的 `user` 值）；请使用稳定的已认证用户身份。 |
| Endpoint URL 显示为 `http://localhost/...` | 在 `docker/.env` 中设置 `ENDPOINT_URL_TEMPLATE=https://<your-dify-domain>/e/{hook_id}` 并重启 API 服务。 |
| Service Principal 访问邮箱返回 `403` 或 `404` | 若为 `403`，请检查 Graph 应用程序权限、管理员同意以及 Exchange 访问/RBAC 规则；若为 `404`，请确认目标地址在租户中拥有有效的 Exchange Online 邮箱。 |
