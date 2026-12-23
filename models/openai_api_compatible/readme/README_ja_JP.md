## 概要

このプラグインは、LLM、リランキング、テキスト埋め込み、音声テキスト変換（STT）、テキスト音声変換（TTS）モデルを含む、OpenAI互換モデルへのアクセスを提供します。開発者は、モデル名やAPIキーなどの設定パラメータを提供することで、簡単にモデルを追加できます。

## 設定

モデルは個別に追加します。このプラグインは `/v1/models` からモデルを自動で取り込みません。
「モデル名」には、プロバイダーのカタログにある完全な ID を入力します。`vendor/chat-model` のような名前空間も含めてください。
ローカル名を使う場合は、API エンドポイントのモデル名欄にプロバイダーの ID を入力します。
モデルに合わせてコンテキスト長と対応機能を設定します。

両方の API が `/v1` 配下にある場合、2 つのモデルに同じ API Base URL を設定します。

| 種類 | API Base URL | プラグインが送信するリクエスト |
| --- | --- | --- |
| LLM（チャット） | `https://gateway.example/v1` | `POST /v1/chat/completions` |
| テキスト埋め込み | `https://gateway.example/v1` | `POST /v1/embeddings` |

ゲートウェイがバージョン指定を求める場合は、その部分を一度だけ含めます。
プラグインがパスを追加するため、ベース URL には `/chat/completions` や `/embeddings` を含めません。
チャットモードでは Chat Completions に対応したモデルを選びます。Messages 専用のモデルには対応するアダプターが必要です。
モデルにアクセスできる API キーを使ってください。保存時の検証リクエストに料金が発生する場合があります。

![](./_assets/openai_api_compatible-01.png)

## ウェブ検索の情報源

プロバイダーの Responses API が `tools[].sources` に対応している場合のみ、「Web search sources」に情報源の ID を入力します。
複数の情報源を指定できる場合は、ID を半角カンマで区切ります。

[Doubao Search Custom](https://docs.volcengine.com/docs/ark/web-search?lang=zh) を使うには、まず Volcengine Ark のコンソールでサービスを有効にします。
Dify のモデル設定で「Responses API」を選び、「Web search sources」に `doubao` だけを入力します。
モデルを保存し、LLM ノードで「Web Search」を有効にします。

## プロンプトキャッシュ

チャットモードで Chat Completions API を使う場合は、ゲートウェイがトップレベルの `cache_control` に対応しているときだけ「Prompt Cache」を有効にします。
例えば、[OpenRouter 経由で Claude を使う場合](https://openrouter.ai/docs/guides/best-practices/prompt-caching#anthropic-claude)、プロンプトの先頭に十分な長さの共通部分があれば、次のリクエストで再利用できます。
短い間隔でリクエストを送る場合は、まず 5 分を選んでください。
間隔が長い場合は 1 時間を選べますが、キャッシュへの書き込み料金が高くなります。
Dify API でモデルの認証情報を保存する際は、`mode=chat` と `api_type=chat_completions` を指定し、`prompt_cache` に `auto`（5 分）または `auto_1h`（1 時間）を設定してください。

## リクエストメタデータ

「リクエストメタデータを有効化」は任意の設定で、既定では無効です。「有効」にすると、各 LLM リクエストに次の 2 つのヘッダーが付与されます。

| ヘッダー | 値 |
| --- | --- |
| `x-dify-app-id` | リクエストを発生させた Dify アプリ |
| `x-dify-user-id` | モデルに渡された Dify のエンドユーザー ID |

ゲートウェイや自前のプロキシはこれらを使って、アプリ単位でトラフィックと利用料を集計できます。アプリ ID は Dify アプリ内からの呼び出しでのみ付与され、Dify はモデルプラグインにワークフロー実行 ID を公開しないため、その値は送信されません。同じ名前のヘッダーを「追加ヘッダー」のモデルパラメータで指定した場合は、そちらが優先されます。
