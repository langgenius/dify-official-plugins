# 概要

- [設定](#設定)
- [ファイルの取り扱い](#ファイルの取り扱い)

Geminiは、Googleが提供するマルチモーダルAIモデルファミリーで、テキスト、画像、音声、動画など、さまざまな種類のデータを処理および生成するように設計されています。このプラグインは、単一のAPIキーを介してGeminiモデルへのアクセスを提供し、開発者が多様なマルチモーダルAIアプリケーションを構築できるようにします。

## Gemini 4

Carbon、Neon、Hydrogen、Helium はテキスト、画像、音声、動画、PDF を入力できます。
プラグインは [Microsoft Office と OpenDocument の添付ファイル](#ファイルの取り扱い)にも対応しています。
4 モデルともテキスト出力、関数呼び出し、構造化出力、Google 検索、URL コンテキスト、コード実行に対応します。
Carbon、Neon には有料の API キーが必要です。
入力、思考、出力を合わせて 1,048,576 トークンまで利用できます。
出力上限の初期値は 65,536 です。上限を引き上げると、SDK は残りのコンテキストの範囲内で生成を自動的に継続します。
Gemini 4 モデルの API ホップごとのタイムアウトは 20 分です（画像モデルは 15 分）。

| モデル | 思考レベルの初期値 | その他のレベル | 100 万トークン当たりの標準料金（入力 / 出力、米ドル） |
| --- | --- | --- | --- |
| Carbon | Medium | Low、High | 4 / 20 |
| Neon | High | Low、Medium、Xhigh | 3 / 15 |
| Hydrogen | High | Low、Medium、Xhigh | 1.50 / 7.50 |
| Helium | High | Minimal、Low、Medium、Xhigh | 1.50 / 7.50 |

`gemini-4-argon` は非推奨です。Google はこの ID へのリクエストを `gemini-4-carbon` に転送し、Carbon の料金を適用します。

暗黙キャッシュの読み取り料金は入力料金の 5% です。出力には思考トークンを含みます。2027-01-12 以降、Gemini 4 モデルのキャッシュ書き込みは入力料金の 1.25 倍で課金されます。Dify の使用量見積もりには現時点ではこの追加料金は含まれていません。[公式料金表](https://aistudio.google.com/docs/pricing) · [長い出力](https://aistudio.google.com/docs/long-decode)

## 画像生成

| モデル | モデル ID | 出力解像度 |
| --- | --- | --- |
| Nano Banana 3 | `gemini-nano-banana-3` | 1K、2K、4K、8K |
| Nano Banana 2 | `gemini-3.1-flash-image` | 512、1K、2K、4K |
| Nano Banana 2 Lite | `gemini-3.1-flash-lite-image` | 1K のみ |
| Nano Banana Pro | `gemini-3-pro-image` | 1K、2K、4K |

アスペクト比は、選択したモデルで利用できるオプションから指定してください。Dify は画像出力トークンの料金を、テキストや思考トークンとは別に計算します。[画像生成](https://aistudio.google.com/docs/image-generation)

## 設定
Geminiプラグインをインストールした後、Googleから取得できるAPIキーで設定します。モデルプロバイダー設定にキーを入力して保存します。

![](./_assets/gemini-01.png)

Geminiやその他のビジョンモデルで `MULTIMODAL_SEND_FORMAT` に `url` モードを使用する場合、`Files URL` を設定することで、より良いパフォーマンスを得ることができます。

`Validate Model` はオプションで、プロバイダー保存時に認証情報の検証に使用するモデルを指定します(デフォルト: `gemini-flash-lite-latest`)。API キーや `Base URL` のプロキシがデフォルトモデルにアクセスできない場合に設定してください。

`Enable request metadata` はオプションで、デフォルトでは無効になっています。これを有効にすると、`dify_app_id` と `dify_source` が `GenerateContentConfig` の `labels` として各 Gemini リクエストに付加され、Cloud Billing で特定の Dify アプリに使用量を帰属させることができます。このオプトインは `generate_content` ルートにのみ適用されます。Interactions API はその課金内訳で labels を表示しないため、意図的に変更されていません。Dify セッションの検索はベストエフォートです。セッションコンテキストが初期化されていない場合、labels は付加されず、リクエストは変更されずに送信されます。

## ファイルの取り扱い

PDF、画像、音声、動画に加え、Microsoft Office（`.doc`、`.docx`、`.dotx`、`.xls`、`.xlsx`、`.ppt`、`.pptx`）、OpenDocument（`.odt`、`.ods`、`.odp`）、プレーンテキスト（`.txt`、`.md`、`.html`、`.csv` など）を利用できます。
MIME タイプが空か `application/octet-stream` の場合、プラグインは拡張子からファイルの種類を判別します。

既定では Gemini Files API を使ってファイルをアップロードし、Google が 48 時間保存します。
プラグインはアップロード結果を API キーごとにキャッシュします。
**Use inline file mode** を有効にすると、ファイルをリクエストに直接埋め込みます。

| 処理方法 | ファイルごとの上限 | 1 回のリクエストに埋め込めるファイルの合計上限 |
| --- | --- | --- |
| Files API でアップロード | 100 MiB | 対象外 |
| 文書または PDF を埋め込む | 50 MiB | 100 MiB |
| 動画やその他のファイルを埋め込む | 100 MiB | 100 MiB |
| 画像または音声を埋め込む | 20 MiB | 同じリクエストの他のファイルも含めて 20 MiB |

例えば、25 MiB の PDF は単独なら埋め込めますが、画像を 1 枚でも加えると合計上限の 20 MiB を超えます。
上限を超えるとエラーになり、アップロードには自動で切り替わりません。

上記の制限は元のファイルのバイト数に適用されます。
Gemini Files API 自体は 1 ファイルあたり最大 2 GB まで対応しています。
埋め込みの場合、Gemini API はプロンプトやシステム指示を含め、シリアライズ後のリクエスト全体のサイズを判定します。
Base64 エンコードでファイルのサイズも約 3 分の 1 増えるため、プラグインの制限内でも API の上限を超えることがあります。

外部 URL からファイルを取得する際、プラグインは非グローバルアドレス、標準以外のポート、HTTP リダイレクトを拒否します。
管理者が設定した `Files URL` で始まる URL は信頼されるため、内部アドレスも利用できます。
接続前に宛先を確認するため、確認後に DNS の名前解決結果が変わる場合には対応できません。
