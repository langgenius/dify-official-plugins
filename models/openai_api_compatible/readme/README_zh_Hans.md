## 概述

此插件提供对 OpenAI 兼容模型的访问,包括 LLM、重排序、文本嵌入、语音转文本（STT）和文本转语音（TTS）模型。开发者可以通过提供模型名称和 API 密钥等配置参数来轻松添加模型。

## 配置

请逐个添加模型。此插件不会从 `/v1/models` 自动导入模型。
将供应商目录中的完整 ID 填入「模型名称」，保留 `vendor/chat-model` 这样的命名空间前缀。
如需使用本地名称，请将上游 ID 填入「API endpoint中的模型名称」。
按模型实际能力设置上下文长度和支持的功能。

如果网关的两个接口都位于 `/v1` 下，请为两个模型填写相同的 API Base URL。

| 类型 | API Base URL | 插件发送的请求 |
| --- | --- | --- |
| 大语言模型（对话） | `https://gateway.example/v1` | `POST /v1/chat/completions` |
| 文本嵌入 | `https://gateway.example/v1` | `POST /v1/embeddings` |

网关要求的版本前缀只需填写一次。
插件会自动拼接接口路径，请在基础地址中省略 `/chat/completions` 和 `/embeddings`。
对话模式要求模型支持 Chat Completions。仅支持 Messages 的模型需要相应的适配器。
请使用有权访问该模型的密钥。保存配置时的验证请求可能产生费用。

![](./_assets/openai_api_compatible-01.png)

## 请求元数据

「启用请求元数据」为可选功能，默认关闭。设为「已启用」后，每个 LLM 请求都会带上两个请求头：

| 请求头 | 值 |
| --- | --- |
| `x-dify-app-id` | 触发该请求的 Dify 应用 |
| `x-dify-user-id` | 传入模型的 Dify 终端用户 ID |

网关或自建代理可据此按应用归集流量与消费。只有在 Dify 应用内调用时才会带上应用 ID；Dify 不会向模型插件暴露工作流运行 ID，因此不会发送该字段。若与「额外请求头」模型参数同名，以模型参数中的值为准。
