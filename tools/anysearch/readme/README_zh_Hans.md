# AnySearch Dify 插件

[English](../README.md) · [源码](https://github.com/langgenius/dify-official-plugins/tree/main/tools/anysearch)

通过 [AnySearch REST API](https://www.anysearch.com/docs/api-endpoints) 在 Dify 工作流和 Agent 中搜索网页、发现垂类数据源并提取正文。

| 工具 | 输入 | 主要输出变量 |
| --- | --- | --- |
| 通用搜索 `search` | `query` | `results`、`result_count`、`metadata` |
| 发现数据源 `discover` | 可选的 `domains`，多个领域用英文逗号分隔 | `domains`、`capabilities`、`metadata` |
| 垂类搜索 `vertical_search` | `query`、`tag` 和可选的 `params_json` | `results`、`result_count`、`metadata` |
| 提取网页正文 `extract` | 公开的 HTTP(S) 地址 `url` 和可选的 `max_chars` | `content`、`title`、`url`、`truncated` |

## 配置

在 Dify 1.17.1 或更高版本中安装 `langgenius/anysearch`，并允许插件通过 HTTPS 访问 `api.anysearch.com`。
**API 密钥**留空即可匿名访问，也可以填写从 [AnySearch 控制台](https://www.anysearch.com/console/api-keys) 获取的密钥。
保存密钥时，插件会读取领域目录来验证密钥，无需执行搜索。
两种访问方式都受服务额度和限流规则约束。

使用 Chatflow 时，推荐 Dify 1.21.0 或更高版本。
在较早版本中，即使工具节点显示了变量的值，流式回复也可能遗漏该值。
如需在旧版中展示网页正文，请在「直接回复」节点中选择「提取网页正文」的 `text` 输出。

## 先搜索，再读取网页

1. 在工作流中添加**通用搜索**节点，将 `query` 设为 `React useEffect cleanup`，将 `max_results` 设为 `3`。
2. 先检查 `result_count`，再从 `results` 中选择结果。
   空数组表示搜索成功但没有匹配结果。
3. 将其中一条结果的 `url` 传给**提取网页正文**节点，下游节点可以直接使用 `content`。

两个搜索工具都支持设置结果数（1 至 10，默认 5）、区域（`auto`、`cn` 或 `intl`）和偏好语言（如 `zh-CN`）。
将 `output_format` 设为 `markdown` 后，结果仍是结构化 JSON，每条结果的正文使用 Markdown 格式。
每条结果都包含标题、网址和正文，缺少正文时会使用摘要。
`metadata` 包含搜索耗时和结果总数。

提取工具接受一个不含凭据的公开网址。
插件会移除 URL 片段并保留查询参数，序列化后的 JSON 请求体不得超过 16 KiB。
`max_chars` 在本地限定正文长度，取值为 1 至 50,000，默认 50,000。
`truncated` 只表示插件是否截短了收到的正文，上游服务也可能截短长文档。

## 发现并查询垂类数据源

1. 运行**发现数据源**，将 `domains` 留空，获取领域列表。
2. 将 `domains` 设为 `code` 或 `code,academic`，再次运行，查看当前可用的标签、说明和必填参数。
3. 在**垂类搜索**中将 `tag` 设为 `code.doc`，将 `query` 设为 `React useEffect cleanup`。
   如需限定搜索 React 文档，在 `params_json` 中填写 `{"library":"react"}`。

`params_json` 接受不超过 16 KiB 的 JSON 对象字符串，参数值的类型应与数据源要求一致。
为 Agent 同时启用发现和垂类搜索工具，它就能按需查询标签与参数。
已知标签时也可以直接执行垂类搜索。

每个工具都会返回 JSON、工作流变量和供 Agent 使用的文本。
可使用 `request_id` 排查单次调用。
额度耗尽（HTTP 402）、触发限流（HTTP 429）等错误可通过 Dify 的错误分支处理。
插件不会自动重试搜索或提取请求。
请将外部内容视为不可信数据。
详见[隐私说明](../PRIVACY.md)。

AnySearch 名称和图标归 AnySearch 团队所有。
