# 概述

- [配置](#配置)
- [文件处理](#文件处理)

Gemini 是 Google 推出的多模态 AI 模型系列,旨在处理和生成各种类型的数据,包括文本、图像、音频和视频。此插件通过单个 API 密钥提供对 Gemini 模型的访问,使开发者能够构建多功能的多模态 AI 应用程序。

## Gemini 4

Carbon、Neon、Hydrogen 和 Helium 支持文本、图像、音频、视频和 PDF 输入。
插件还支持 [Microsoft Office 和 OpenDocument 附件](#文件处理)。
四个模型都支持文本输出、函数调用、结构化输出、Google 搜索、URL 上下文和代码执行。
Carbon 和 Neon 需要启用付费的 API 密钥。
输入、思考与输出共用 1,048,576 token 的上下文。
输出上限默认为 65,536，提高上限后 SDK 会在剩余上下文内自动续写。
Gemini 4 模型每个 API 跳转的超时为 20 分钟（图像模型为 15 分钟）。

| 模型 | 默认思考等级 | 其他等级 | 每百万输入 / 输出 token 的标准价（美元） |
| --- | --- | --- | --- |
| Carbon | Medium | Low、High | 4 / 20 |
| Neon | High | Low、Medium、Xhigh | 3 / 15 |
| Hydrogen | High | Low、Medium、Xhigh | 1.50 / 7.50 |
| Helium | High | Minimal、Low、Medium、Xhigh | 1.50 / 7.50 |

`gemini-4-argon` 已弃用。Google 会将使用此 ID 的请求转发到 `gemini-4-carbon`，并按 Carbon 的价格计费。

隐式缓存读取按输入价格的 5% 计费，输出用量包含思考 token。自 2027-01-12 起，Gemini 4 模型的缓存写入按输入价格的 1.25 倍计费；Dify 用量估算尚未包含该附加费。[官方价格](https://aistudio.google.com/docs/pricing) · [长输出](https://aistudio.google.com/docs/long-decode)

## 图像生成

| 模型 | 模型 ID | 输出分辨率 |
| --- | --- | --- |
| Nano Banana 3 | `gemini-nano-banana-3` | 1K、2K、4K、8K |
| Nano Banana 2 | `gemini-3.1-flash-image` | 512、1K、2K、4K |
| Nano Banana 2 Lite | `gemini-3.1-flash-lite-image` | 仅 1K |
| Nano Banana Pro | `gemini-3-pro-image` | 1K、2K、4K |

请从所选模型支持的选项中选择宽高比。Dify 将图像输出 token 与文本和思考 token 分开计费。[图像生成](https://aistudio.google.com/docs/image-generation)

## 配置
安装 Gemini 插件后,使用您从 Google 获取的 API 密钥进行配置。在模型提供商设置中输入密钥并保存。

![](./_assets/gemini-01.png)

如果您在 Gemini 和其他视觉模型中同时对 `MULTIMODAL_SEND_FORMAT` 使用 `url` 模式,可以设置 `Files URL` 以获得更好的性能。

`Validate Model` 为可选项,用于指定保存凭据时进行验证的模型(默认 `gemini-flash-lite-latest`)。如果您的 API Key 或 `Base URL` 代理无法访问默认模型,请设置此项。

`Enable request metadata` 为可选项,默认禁用。启用后,会将 `dify_app_id` 和 `dify_source` 作为 `labels` 附加到 `GenerateContentConfig` 的每次 Gemini 请求中,以便在 Cloud Billing 中将用量归因到特定的 Dify 应用。此选项仅适用于 `generate_content` 路由;Interactions API 不会在其账单明细中显示 labels,因此有意不受影响。Dify 会话查找采用尽力而为的方式:如果会话上下文未初始化,则不会附加任何 labels,请求将保持不变发送。

## 文件处理

除了 PDF、图像、音频和视频，插件还支持 Microsoft Office（`.doc`、`.docx`、`.dotx`、`.xls`、`.xlsx`、`.ppt`、`.pptx`）、OpenDocument（`.odt`、`.ods`、`.odp`）和纯文本文件（如 `.txt`、`.md`、`.html`、`.csv`）。
如果 MIME 类型为空或为 `application/octet-stream`，插件会根据扩展名识别文件类型。

默认情况下，插件通过 Gemini Files API 上传文件，Google 会保留文件 48 小时。
插件按 API 密钥分别缓存上传结果。
开启**使用内嵌文件模式**后，插件会把文件直接放进请求。

| 处理方式 | 单个文件上限 | 单次请求的内嵌文件总量上限 |
| --- | --- | --- |
| Files API 上传 | 100 MiB | 不适用 |
| 内嵌文档或 PDF | 50 MiB | 100 MiB |
| 内嵌视频或其他文件 | 100 MiB | 100 MiB |
| 内嵌图像或音频 | 20 MiB | 20 MiB，含同一请求中的所有其他文件 |

例如，单独内嵌一份 25 MiB 的 PDF 可以通过插件检查，加上任意一张图片就会超过 20 MiB 的总量上限。
超限时插件会报错，无法自动切换到上传模式。

以上限制按原始文件字节数计算。
Gemini Files API 本身允许单个文件最大为 2 GB。
对于内嵌模式，Gemini API 按序列化后的整个请求计算大小，其中包括提示词和系统指令，Base64 编码也会使文件体积增加约三分之一。
因此，通过插件检查的请求仍可能超过 API 的限制。

从外部 URL 读取文件时，插件会拒绝非公网地址、非标准端口和 HTTP 重定向。
管理员配置的 `Files URL` 前缀受信任，可以指向内部地址。
插件在连接前检查目标地址，无法防止检查后 DNS 解析结果发生变化。
