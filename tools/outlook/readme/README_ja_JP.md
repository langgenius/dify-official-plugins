# Outlook

[English](../README.md) | [简体中文](README_zh_Hans.md) | 日本語

Microsoft Graph を通じて Microsoft Outlook と Dify を連携し、メールの読み取り・下書き作成・送信・返信・転送・整理や、カレンダーの予定と空き時間の管理を行います。

**バージョン:** 1.1.0 | **最低 Dify バージョン:** 1.7.0

## 認証モード

| モード | アクセスするメールボックス | 適した用途 | ツールの `Mailbox` パラメーター |
|---|---|---|---|
| **OAuth** | Dify コンソールで連携した Microsoft アカウント（その資格情報を使う全員で共有） | 固定の 1 つのメールボックスを対象とするワークフローやアプリ | 非対応 |
| **サービス プリンシパル** | 管理者が指定したメールボックス（`Default Mailbox` またはツールの `Mailbox`）にアプリとしてアクセス | 組織メールボックスや共有メールボックスの自動化ワークフロー | 対応（ノードのフォーム項目） |
| **ユーザーごとにサインイン** | チャットを利用する各ユーザー自身の Microsoft メールボックス | 複数人が使うチャット エージェント | 非対応 |

プラグインには複数の認証資格情報を併用できます。
使用する資格情報はエージェントまたはワークフローのノードごとに選択します。

## ツール一覧

| カテゴリ | ツール（`ID`） | 概要 |
|---|---|---|
| メール | **List Messages**（`list_messages`）、**Get Message**（`get_message`） | 受信トレイやフォルダーのメール一覧取得、本文詳細と添付ファイル ID の取得 |
| メール | **Download Attachment**（`download_attachment`） | メールのファイル添付を Dify にダウンロード |
| メール | **Send Message**（`send_message`） | プレーンテキストの新規メールを直接送信（小さいファイルを添付可能） |
| メール | **Draft Email**（`draft_email`）、**List Draft Emails**（`list_draft_emails`） | 新規下書きの作成と既存の下書き一覧の取得 |
| メール | **Add Attachment to Draft**（`add_attachment_to_draft`）、**Send Draft**（`send_draft`） | 未送信の下書きへのファイル添付と下書きの送信 |
| メール | **Reply**（`reply_message`）、**Reply All**（`reply_all_message`）、**Forward**（`forward_message`） | ネイティブの返信・転送下書きの作成（任意で即時送信・添付追加） |
| メール | **Prioritize Email**（`prioritize_email`）、**Flag Email**（`flag_email`） | メールの重要度やフォローアップ フラグの設定 |
| カレンダー | **List Calendar Groups**（`list_calendar_groups`）、**List Calendars**（`list_calendars`） | カレンダー グループ（共有カレンダーを含むグループなど）とカレンダーの一覧取得 |
| カレンダー | **List Events**（`list_events`）、**Search Events**（`search_events`） | カレンダーの予定一覧の取得、キーワードや日付範囲での予定検索 |
| カレンダー | **Get Schedule (Free/Busy)**（`get_schedule`） | メールアドレスまたはカレンダー グループを指定した空き時間の確認 |
| カレンダー | **Create Event**（`create_event`）、**Get Event**（`get_event`）、**Update Event**（`update_event`）、**Delete Event**（`delete_event`） | カレンダー予定の作成・取得・更新・削除 |
| アカウント | **Sign Out of Outlook**（`outlook_sign_out`） | **ユーザーごとにサインイン**モードで現在のユーザーの保存済みサインインを削除 |

## 手順 1: Microsoft Entra ID にアプリを登録する

すべてのモードで Microsoft Entra ID のアプリ登録が必要です。
ポータルの操作手順は [Microsoft のアプリ登録クイックスタート](https://learn.microsoft.com/en-us/entra/identity-platform/quickstart-register-app) を参照してください。

1. Microsoft Entra 管理センターで新しいアプリ登録を作成します。
   対象ユーザーに応じてアカウントの種類を選択してください（1 つの組織向けにはシングル テナント、`common` や個人用 Microsoft アカウントを使う場合は対応するマルチテナントまたは個人アカウント向けの設定）。
2. **Overview** で **Application (client) ID** と **Directory (tenant) ID** をコピーします。
3. **API permissions** > **Add a permission** > **Microsoft Graph** で、使用するモードに必要なアクセス許可を追加します。

   | アクセス許可 | 種類 | 必要なモード |
   |---|---|---|
   | `Mail.Read`、`Mail.ReadWrite`、`Mail.Send`、`Calendars.ReadWrite`、`Calendars.Read.Shared`、`offline_access` | 委任（Delegated） | OAuth、ユーザーごとにサインイン |
   | `Mail.ReadWrite`、`Mail.Send`、`Calendars.ReadWrite` | アプリケーション（Application） | サービス プリンシパル |

4. 必要に応じて管理者の同意を付与します。
   サービス プリンシパルでは管理者の同意が必須であり、組織内で委任モードを運用する場合も一般ユーザーの同意ブロックを防ぐため管理者の同意を付与することを推奨します。
   組織のポリシーや個人アカウントの設定によっては、引き続き認証や同意のプロンプトが表示される場合があります。
5. **Certificates & secrets** > **Client secrets** で新しいシークレットを作成し、**Value** をすぐにコピーします（**Secret ID** は使用しません）。

   ![クライアント シークレットの Value をコピー](../_assets/entra-client-secret.png)

6. すべてのモードに **Microsoft Cloud** 設定（`Global`、`US Government`、`US Government DoD`、21Vianet 運営の `China`）があり、サインイン ホストと Microsoft Graph エンドポイントをまとめて切り替えられます。

## 手順 2: Dify でモードを設定する

### OAuth

1. Dify で **プラグイン** > **Outlook** を開き、**Add OAuth** の横にある設定アイコンをクリックします。
2. ダイアログに表示されたリダイレクト URI をコピーし、Entra アプリ登録の **Authentication** > **Add Redirect URI** > **Web** に追加します。
3. **Client ID**、**Client Secret**、**Tenant ID**（対応するマルチテナントまたは個人アカウント登録を使う場合のみ空欄または `common`）を入力し、**Microsoft Cloud** を選んで保存します。

   ![OAuth クライアント設定](../_assets/dify-oauth-client-settings.png)

4. **Add OAuth** をクリックし、ツールで共有するメールボックスの Microsoft アカウントでサインインします。

### サービス プリンシパル

1. アプリに手順 1 の Graph **アプリケーション**のアクセス許可があり、管理者の同意が付与されていることを確認します。
   Microsoft Graph のアプリケーション許可と Exchange RBAC の許可は加算的に適用されるため、スコープ付きの Exchange RBAC 割り当てだけでは既存の組織全体の Entra アプリケーション許可は狭まりません。
   アクセスを特定のメールボックスに制限する必要がある管理者は、競合する無制限の許可を削除または置き換える手順を含め、Microsoft の [Exchange Online のアプリケーション RBAC](https://learn.microsoft.com/en-us/exchange/permissions-exo/application-rbac) の完全な手順に従ってください。
2. Dify で **プラグイン** > **Outlook** > **Add API Key** を開き、**Service Principal** を選択して、**Tenant ID**（ディレクトリ ID。`common` は不可）、**Client ID**、**Client Secret**、**Default Mailbox**（例: `support@contoso.com`）、**Microsoft Cloud** を入力します。
3. 保存時にプラグインはアプリ トークンを取得し、既定のメールボックスの受信トレイを読み取ってアクセスを検証します。
4. エージェントのツールやワークフローのノードで既定のメールボックスを変更するには、そのツールの設定フォームで **Mailbox** を指定します。

### ユーザーごとにサインイン

1. **プラグイン** > **Outlook** > **ENDPOINTS** で **+** をクリックし、名前を入力して保存し、生成された公開 HTTPS の `.../outlook/callback` URL をコピーします。

   ![エンドポイントのコールバック URL をコピー](../_assets/dify-endpoint-url.png)

   セルフホストの Dify で `http://localhost/...` が表示される場合は、`docker/.env` に `ENDPOINT_URL_TEMPLATE=https://<your-dify-domain>/e/{hook_id}` を設定し、デプロイ構成に合わせて API サービスを再起動（`docker compose up -d api`）して公開 HTTPS コールバック URL が生成されるようにしてください。
2. Entra アプリ登録の **Authentication** > **Add Redirect URI** > **Web** を開き、コピーした `https://.../outlook/callback` URL をそのまま登録します。
3. Dify の **プラグイン** > **Outlook** > **Add API Key** で **Mode** に **Each user signs in** を選び、**Tenant ID**（自組織のディレクトリに制限するため入力を推奨）、**Client ID**、**Client Secret**、**Sign-in Callback URL**、**Microsoft Cloud** を入力して、**Default Mailbox** は空欄のまま保存します。

   ![ユーザーごとにサインインの認証フォーム](../_assets/dify-per-user-form-bottom.png)

4. エージェントに **Outlook** ツール（`outlook_sign_out` を含む）を追加し、Outlook の資格情報メニューで OAuth やサービス プリンシパルではなくこの資格情報を選択します。

   ![エージェントでユーザーごとの資格情報を選択](../_assets/agent-credential.png)

5. エージェントのプロンプトに次のような指示を追加します。

   ```
   Outlook ツールを使って、現在のユーザー自身のメールボックスとカレンダーにアクセスできます。
   - ツールがサインイン リンクを返したら、そのリンクを変更せずユーザーに渡し、サインイン後にチャットへ戻るよう案内してください。
     ユーザーが返信したら同じツールを再実行してください。
   - 既定では下書きを作成し、ユーザーが明確に送信を依頼した場合に送信してください。
   - ツールのエラーを正確に伝え、メールやカレンダーのデータを捏造しないでください。
   - サインアウトやアカウント変更を依頼されたら outlook_sign_out を呼び出してください。
   ```

6. 初回利用時、ツールは 15 分間有効なサインイン リンクを返します。
   認可コードが失効する前に引き換えられるよう、ユーザーはサインイン後すみやかに（約 10 分以内に）チャットへ戻って返信する必要があります。
   コードが期限切れになった場合は、再度ツールを実行すると新しい 15 分間有効なリンクが発行されます。

## 使い方の注意点

### メールの確認と新規作成

- `list_messages` でメールを探し、その ID を `get_message` に渡して本文と添付ファイル ID を取得します。
  メール ID と添付ファイル ID を `download_attachment` に渡すとファイルを取得できます。
- 新規メールは `draft_email` で下書きを作成し、必要に応じて `add_attachment_to_draft` でファイルを添付した後、内容を確認して同じ `draft_id` を `send_draft` に渡します。
  既存の下書きは `list_draft_emails` で検索できます。
- 新規メールをすぐに送信する場合は `send_message` を使います。

### 返信・全員に返信・転送

- `reply_message` と `reply_all_message` は `message_id` と `comment` が必須です。
  Outlook が返信先を選択し、元のスレッドと引用文を保持します。
- `forward_message` は `message_id`、`to_recipients`、`comment` が必須で、Outlook 側で元の本文と既存の添付ファイルを保持します。
- `comment` には新しく追加する返信または転送の本文だけを指定してください。
  `body_type` の既定値は `text`（HTML をエスケープし改行を保持）で、`html` も指定できます。
- `send` の既定値は `false` で、まず下書きを作成して `draft_id` と `web_link` を返すため、確認後に `send_draft` で送信できます。
  信頼できない受信メールを処理するワークフローでは `send=false` に固定し、確認後に `send_draft` を呼び出す運用にしてください。
- `additional_to` と `additional_cc` にはカンマ区切りのアドレスを指定でき、既存の To/Cc グループを保持したまま大文字・小文字を区別せず重複を除外して追加します。
- `reply_message`、`reply_all_message`、`forward_message`、`add_attachment_to_draft` で新しく追加する添付ファイルの上限は、Global および China クラウドでは 1 ファイル 25 MiB、US Government および US Government DoD クラウドでは 3 MiB 未満です。
  `send_message` は大容量アップロードに対応していないため、添付ファイルは小さく抑える（合計数 MB 以内）か下書きフローを使用してください。
  テナント全体のメッセージ サイズ上限や、共有・委任メールボックスにおける [Microsoft のアップロード セッション制限](https://learn.microsoft.com/en-us/graph/api/attachment-createuploadsession?view=graph-rest-1.0) は引き続き適用されます。
- `reply_message`、`reply_all_message`、`forward_message` で宛先更新または添付ファイルのアップロードに失敗した場合、送信は中止され、作成済みの下書きとアップロード完了済みの添付ファイルは下書きフォルダーに残ります（`success=false` と `draft_id`、`web_link` を返します）。
  `add_attachment_to_draft` も一部のファイルで失敗すると `success=false` と完了分の `attachments`、`count` を返します。
  添付の重複を防ぐため、再試行の前に下書きフォルダーを確認してください。
- `sent=true` は Microsoft Graph が送信リクエストを受理したことを示し、配信完了の保証ではありません。
  作成または送信時のタイムアウトでは結果が不明のままになることがあるため（`sent=false`、詳細は `error`）、再試行前に下書きまたは送信済みアイテムを確認してください。
- `draft_id` は作成時の下書き ID（送信後は参照できなくなる場合があります）であり、`web_link` は未送信の下書きを確認するためのリンクです。

### カレンダー

- 基本的なカレンダー操作は `list_calendars` の後に `list_events`、`search_events`、または `create_event` を実行します。
- `list_calendar_groups` で *People's calendars* などのグループを取得し、その `calendar_group_id` を `list_calendars`、`list_events`、`search_events`、または `get_schedule` に渡すと、共有権限の範囲内でグループ化されたカレンダーや共有カレンダーを参照できます。
- `list_events` と `search_events` は該当情報がある場合に `location` と `online_meeting_url`（および `is_online_meeting`）を返します。
  グループ内に読み取れないカレンダーが含まれる場合でも、両ツールは読み取れたカレンダーの予定を返しつつ、失敗したカレンダーごとのエラーを `errors` に記録します。
- `get_schedule` は `emails` または `calendar_group_id` で空き時間を確認しますが、[個人用 Microsoft アカウントでは利用できません](https://learn.microsoft.com/en-us/graph/api/calendar-getschedule?view=graph-rest-1.0)。

## 出力変数

ワークフローでは `success`（真偽値）と `error`（文字列、成功時は空）で分岐し、下記の型付き変数で後続のノードに結果を渡せます。
操作と結果に応じて、テキスト、JSON、ファイルも返されます。
`list_events` と `search_events` は `success=true` でも、個別カレンダーの取得失敗が `errors` に含まれていないか確認してください。
`download_attachment` のファイルを使う前に `downloaded` を確認してください。
ダウンロード可能なファイル内容がない添付では、`success=true` と `downloaded=false` が返る場合があります。

| ツール | 出力変数（`success`、`error` 以外） |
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

## セッション、セキュリティ、プライバシー

- **ユーザーごとにサインイン**モードでのセッション分離は、信頼できる Dify のユーザー ID（`user_id`）に依存します。
  ログイン不要の公開 Web アプリではブラウザーや Cookie の状態ごとに別の匿名 ID が割り当てられ、Service API を利用する場合は認証済みのバックエンド ID から安定した `user` 値を導出する必要があります（URL パラメーターで編集可能なユーザー ID を渡す方法は使用しないでください）。
- ユーザーごとのトークンはプラグインのストレージに暗号化して保存され（クライアント ID とユーザー ID でキー分けし、クライアント シークレットから導出した鍵で暗号化）、ツールの出力結果には含まれません。
- クライアント シークレットを更新すると保存済みのユーザー トークンは無効になり、全ユーザーの再サインインが必要になります。
- 他人のサインイン リンクを開いてサインインすると自分のメールボックスが相手のチャットに連携されてしまうため、自分で要求したサインイン リンクのみを開くようユーザーに周知してください（コールバック画面にも警告とキャンセル用リンクがあります）。
- ツールの実行入力は Microsoft Graph へ送信され、取得したメールやカレンダーの内容は Dify アプリに取り込まれ、`download_attachment` のファイルは Dify インスタンスのファイル アクセス設定に従って提供されます。
  詳細は [PRIVACY.md](../PRIVACY.md) を参照してください。

## トラブルシューティング

| 症状 | 原因と対処 |
|---|---|
| `AADSTS50011` リダイレクト URI の不一致 | Entra の **Authentication** > **Web** に正確なリダイレクト URI（**ユーザーごとにサインイン**では `https://.../outlook/callback` のエンドポイント URL）を登録してください。 |
| `AADSTS7000215` または無効なクライアント シークレット | Secret ID ではなくクライアント シークレットの **Value** を入力し、有効期限切れでないか確認してください。 |
| `OAuth credential ... could not be refreshed` | OAuth のサインインが期限切れまたは取り消されています。Dify で OAuth 資格情報を再認証するか、別の資格情報に切り替えてください。 |
| `outlook_sign_out` がワークスペース共有資格情報と返す | エージェントが OAuth またはサービス プリンシパルの資格情報を使っています。**ユーザーごとにサインイン**の資格情報を選択してください。 |
| 別ブラウザーや呼び出しごとに再サインインを求められる | Dify のユーザー ID が変化しています（匿名ブラウザー/Cookie の変更や Service API の `user` 値の不一致）。認証済みの一貫したユーザー ID を渡してください。 |
| エンドポイント URL が `http://localhost/...` になる | `docker/.env` に `ENDPOINT_URL_TEMPLATE=https://<your-dify-domain>/e/{hook_id}` を設定し、API サービスを再起動してください。 |
| サービス プリンシパルでメールボックスに対し `403` または `404` が返る | `403` は Graph のアプリケーション許可、管理者の同意、Exchange のアクセス/RBAC 設定を確認し、`404` は対象アドレスがテナント内の有効な Exchange Online メールボックスか確認してください。 |
