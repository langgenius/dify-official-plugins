# SoMark Dify Plugin

## Overview / 简介

SoMark is a DocAI that can convert diverse documents—such as PDFs, images, and more—into structured Markdown or JSON. It is designed to work seamlessly across all scenarios.

SoMark 是一款 DocAI 产品，能够将各种文档（如 PDF、图片等）转换为结构化的 Markdown 或 JSON 格式。它旨在无缝适用于所有场景。

It breaks the traditional trade-off between accuracy, speed, and cost, delivering precise document parsing in milliseconds with minimal hardware resources.

它打破了传统 OCR 在准确性、速度和成本之间的权衡，以极少的硬件资源在毫秒级内提供精确的文档解析。

The resulting structured data is AI-native, ready to power LLM training, enhance RAG systems, and enable intelligent agents.

生成的结构化数据是 AI 原生的，可直接用于 LLM 训练、增强 RAG 系统和赋能智能体 (Agent)。

## Key Advantages / 核心优势

SoMark pioneers the proprietary 「OXR」algorithm, extending traditional OCR (Optical Character Recognition) into Optical Everything Recognition.

SoMark 首创了专有的「OXR」算法，将传统的 OCR（光学字符识别）扩展为 OXR（光学万物识别）。

From basic layout segmentation and reading-order recovery to complex elements such as tables, formulas, images, and even chemical notations, every component can be accurately extracted and reconstructed. The output is a complete, highly structured representation of the document.

从基础的版面分割和阅读顺序还原，到复杂的元素（如表格、公式、图片，甚至化学符号），所有组件都能被准确提取和重构。输出的是文档的完整、高度结构化的表示。

![](../_assets/somark-features.png)

Built on this powerful OXR algorithm, SoMark achieves the perfect balance of accuracy, speed, and cost:

基于强大的 OXR 算法，SoMark 实现了准确性、速度和成本的完美平衡：

- **Accurate / 精准**: Ultra-fine granularity— coordinate-traceable parsing for 21 document element types

  超细粒度——对 21 种文档元素类型进行坐标可追溯的解析
- **Fast / 快速**: Exceptional performance—parsing 100 pages in as little as 5 seconds

  卓越性能——解析 100 页仅需 5 秒
- **Economical / 经济**: Robust efficiency—private deployment can start with just a single RTX 3090

  高效能——私有化部署仅需单张 RTX 3090 即可启动

SoMark delivers strong general-purpose recognition capability. A single API call handles document parsing across all formats and scenarios.

SoMark 提供强大的通用识别能力。只需一个 API 调用即可处理所有格式和场景的文档解析。

### Supported Industries & Use Cases / 支持的行业与用例:

- **Finance / 金融**: research reports, financial statements, prospectuses

  研报、财报、招股书
- **Research / 科研**: academic papers, programming books, patent documents

  学术论文、编程书籍、专利文档
- **Education / 教育**: exam papers, workbooks, textbooks, scanned books

  试卷、教辅、教材、扫描书籍
- **Manufacturing / 制造**: forms, industrial manuals, engineering drawings

  表单、工业手册、工程图纸
- **Legal / 法律**: regulations, contracts, industry standards

  法规、合同、行业标准
- **Others / 其他**: white papers, PPTs, handwritten notes, vertical text, magazines, newspapers

  白皮书、PPT、手写笔记、竖排文本、杂志、报纸

### Supported File Formats / 支持的文件格式:

- **PDF & Images / PDF 与图片**: PDF, PNG, JPG/JPEG, BMP, TIFF, JP2, DIB, PPM, PGM, PBM, GIF, HEIC/HEIF, WEBP, XPM, TGA, DDS, XBM
- **Office Documents / Office 文档**: DOC, DOCX, PPT, PPTX, XLS, XLSX

## Features / 特色功能

- **Image Understanding / 图片理解**: Comprehensively understands image content and generates accurate descriptions for pictures within documents.

  全面理解图片内容，并为文档中的图片生成准确描述。
- **Embedded Image Restoration / 行内图、表中图还原**: Recovers images embedded within text paragraphs and table cells, precisely presenting the original, complex information.

  还原嵌入在文本段落和表格单元格中的图片，精确呈现原始的复杂信息。
- **Watermark Resistance with Seal Recognition / 抗水印与印章识别**: Removes watermark interference, identifies seals/stamps, and extracts clean, pure content.

  去除水印干扰，识别印章/图章，提取干净纯粹的内容。
- **Heading Hierarchy Recognition / 标题层级识别**: Recognizes and extracts the hierarchy of headings in a document.

  识别文档中的标题层级，提取标题的层级结构。
- **Cross-Page Table Patching / 表格跨页拼接**: Merges tables that span multiple pages, preserving the structure of the original document.

  合并跨页的表格，保留原始文档的表格结构。
- **Cross-Page Text Patching / 文字跨页拼接**: Merges text that spans multiple pages, preserving the original document structure.

  合并跨页的文字，保留原始文档的结构。
- **Page Rotation / 页面方向矫正**: Turns sideways or upside-down pages upright before parsing. Off by default.

  解析前先把横置或倒置的页面转正，默认关闭。
- **Word Tracing / 字符级回溯**: Returns the coordinates of every character in the JSON, for locating and highlighting text in the original. Off by default.

  在 JSON 里返回每个字符的坐标，用于在原文上定位和高亮，默认关闭。

## Next Steps and To-Do List / 后续计划与待办事项

### Expanded File Format Support / 扩展文件格式支持
- Spreadsheets / 电子表格: CSV, XLSM, XLTX, XLTM, QPW
- Text Documents / 文档: WPD, TXT
- Presentations / 演示文稿: HTML

### New Advanced Features / 新增高级功能
- Auto Table Rotation / 自动表格旋转
- Statistical Charts to Tables / 统计图表转表格
- Multilingual Recognition & Parsing / 多语言识别与解析

## Getting Started / 快速开始

### Configuration Steps / 配置步骤

1.  Log into your Dify platform.

    登录您的 Dify 平台。
2.  Go to **"Tools" -> "Plugin Market"**, search for **"SoMark"** plugin and add it.

    前往 **"工具" -> "插件市场"**，搜索 **"SoMark"** 插件并添加。
3.  Configure the SoMark plugin parameters:

    配置 SoMark 插件参数：

    *   **Base URL** (required / 必填): The address of the SoMark service.

        SoMark 服务的 Base URL。

        - For SoMark API, fill in `https://somark.cn/api/v1` (China site) or `https://somark.ai/api/v1` (international site).

          使用 SoMark API 时，国内站填写 `https://somark.cn/api/v1`，国外站填写 `https://somark.ai/api/v1`。
        - For a private deployment, fill in your SoMark service Base URL (e.g. `https://somark.your-domain.com/api/v1`). The URL must start with `http://` or `https://`.

          私有化部署时，填写您的 SoMark 服务 Base URL（如 `https://somark.your-domain.com/api/v1`），必须以 `http://` 或 `https://` 开头。
        - For the OXR Free API, choose **OXR Free API** (`https://free-oxr.somark.cn/api/v1`). No API Key is needed. Each file may be up to 10 MB and 20 pages, and only PDF, PNG, JPG, JPEG, BMP, TIF, TIFF and WebP are accepted; a file over these limits is refused before upload, never truncated.

          使用 OXR Free API 时，请选择 **OXR Free API**（`https://free-oxr.somark.cn/api/v1`），无需 API Key。单文件不超过 10 MB、20 页，仅支持 PDF、PNG、JPG、JPEG、BMP、TIF、TIFF、WebP；超出限制的文件在上传前即被拒绝，不会截断解析。
        - SoMark official addresses (somark.cn, somark.ai, somark.tech) must use `https://`. An official address entered as a custom URL is treated as the SoMark API.

          SoMark 官方地址（somark.cn、somark.ai、somark.tech）必须使用 `https://`；以自定义地址填写的官方地址，按 SoMark API 处理。

    *   **API Key**:

        - **Required** when using **SoMark API**. The plugin will validate your key against the SoMark service when you save.

          使用 **SoMark API** 时**必填**。保存时插件会请求 SoMark 服务校验 API Key 有效性。
        - **Not used** by the OXR Free API: even if filled in, it is never sent there.

          OXR Free API **不使用** API Key：即使填写了也不会发送。
        - **Optional** for a private deployment (leave it blank if the deployment does not require authentication). When left blank, no `api_key` field is sent at all.

          私有化部署时**按需填写**（部署不要求鉴权时可留空）。留空时请求中不带 `api_key` 字段。
        - *No API Key?* 免费领取 1000 页额度：[国内站](https://somark.cn/workbench/purchase) | [国外站](https://somark.ai/studio/purchase)

4.  Save your configuration.

    保存配置。

![](../_assets/somark-credential-config.png)

### Sign in with SoMark / 浏览器登录授权（无需复制 API Key）

Instead of an API Key you can authorize the plugin in your browser (SoMark API only).

也可以不填 API Key，直接在浏览器里授权插件。仅适用于 SoMark API；OXR Free API 和私有化部署仍使用上面的 Base URL 与 API Key 表单。

1.  In the plugin settings, open **Setup OAuth client** (once per workspace), choose the **SoMark site** and click **Save and authorize**.

    在插件设置中打开 **配置 OAuth 客户端**（每个工作区只需一次），选择 **SoMark 站点**（国内站或国外站），点击 **保存并授权**。
2.  On the SoMark page, sign in, choose a project and confirm. You are sent back to Dify.

    在打开的 SoMark 页面登录、选择项目并确认授权，页面会自动跳回 Dify。

Parsing and usage count against the chosen project. Finish within 5 minutes in the same browser. A self-hosted Dify must set `CONSOLE_API_URL` and be reachable over `https://` (`http://` on `localhost`, or on a callback address registered with SoMark). The authorization lasts at most 30 days and can be revoked in the SoMark workbench.

解析用量计入所选项目。请在 5 分钟内、于同一浏览器完成授权。自建 Dify 需设置 `CONSOLE_API_URL`，并通过 `https://` 访问（`http://` 仅限 `localhost`，或已在 SoMark 登记的回调地址）。授权最长 30 天，可在 SoMark 工作台的应用授权中撤销。

### Usage in Workflow / 在工作流中使用

#### Step 1: Add the SoMark Document Parser Tool Node / 第一步：添加 SoMark 文档解析 工具节点

In your Dify workflow, click **"+"** to add a new node, select **"Tools"**, then find and add the **SoMark > SoMark Document Parser** node.

在 Dify 工作流中，点击 **"+"** 添加新节点，选择 **"工具"**，找到并添加 **SoMark > SoMark 文档解析** 节点。

![](../_assets/add-somark-tool-node.png)

#### Step 2: Configure Input Variables / 第二步：配置输入变量

In the **SoMark Document Parser** node panel, configure the **File** input:

在 **SoMark 文档解析** 节点面板中，配置 **文件** 输入：

- Click the variable icon **`{x}`** in the **File** input field.
  点击 **文件** 输入框中的变量图标 **`{x}`**。
- Select the file variable you defined in the upstream node.
  选择您在上游节点中定义的文件变量。

For more parameters (such as output format and feature toggles), see **Input Parameters / 输入参数** below.

更多参数（如输出格式、功能开关等）请参考下方 **Input Parameters / 输入参数**。

**Note / 注意**:

- The API Key and Base URL are automatically injected from the plugin configuration — you do **not** need to enter them manually in the node.
- On a self-hosted Dify, tool nodes run inside the plugin runtime (plugin-daemon). Ensure it can reach the configured Base URL (network egress / proxy / DNS).

- API Key 和 Base URL 由插件配置自动注入，**无需**在节点中手动输入。
- 自建的 Dify 中，工具节点在插件运行时（plugin-daemon）中执行。请确保该运行环境能够访问你配置的 Base URL（出网 / 代理 / DNS）。

![](../_assets/input-variables-config.png)

#### Step 3: Reference the Output in Downstream Nodes / 第三步：在下游节点中引用输出

After the node executes, its output variables become available for all downstream nodes (e.g., LLM, Text Splitter, Code node). Click **`{x}`** in any downstream node's input field and select from the SoMark node's output variables.

节点执行完成后，其输出变量可在所有下游节点（如 LLM、文本分割、代码节点）中使用。在任意下游节点的输入框中点击 **`{x}`**，即可选择 SoMark 节点的输出变量。

#### Input Parameters / 输入参数

| Parameter / 参数 | Type / 类型   | Required / 必填 | Description / 描述 |
| :--------------- | :------------ | :-------------- | :----------------- |
| `File` (文件) | File / 文件         | Yes / 是        | Supported files: PDF, PNG, JPG, JPEG, BMP, TIFF, JP2, DIB, PPM, PGM, PBM, GIF, HEIC, HEIF, WEBP, XPM, TGA, DDS, XBM, DOC, DOCX, PPT, PPTX, XLS, XLSX. Max 200 MB / 300 pages. <br> 支持的文件：PDF、PNG、JPG、JPEG、BMP、TIFF、JP2、DIB、PPM、PGM、PBM、GIF、HEIC、HEIF、WEBP、XPM、TGA、DDS、XBM、DOC、DOCX、PPT、PPTX、XLS、XLSX。最大 200 MB / 300 页。 |
| `Output Formats` (输出格式) | Multi-select / 多选      | No / 否         | Select one or more output formats. Supported options: `Markdown`, `JSON`. If left empty, the default outputs are `Markdown` and `JSON`. <br> 选择一个或多个输出格式。支持：`Markdown`、`JSON`。如果不选择，则默认输出 `Markdown` 和 `JSON`。 |
| `Image Format` (图片格式) | Single-select / 单选      | No / 否         | Image output format. Supported options: `URL`, `Base64`, `None`. Default: `URL`. <br> 图片输出格式。支持：`URL`、`Base64`、`None`。默认值：`URL`。 |
| `Formula Format` (公式格式) | Single-select / 单选      | No / 否         | Formula output format. Supported options: `LaTeX`, `MathML`, `ASCII`. Default: `LaTeX`. <br> 公式输出格式。支持：`LaTeX`、`MathML`、`ASCII`。默认值：`LaTeX`。 |
| `Table Format` (表格格式) | Single-select / 单选      | No / 否         | Table output format. Supported options: `HTML`, `Markdown`, `Image`. Default: `HTML`. In Markdown mode, merged cells are expanded into individual cells with duplicated content. <br> 表格输出格式。支持：`HTML`、`Markdown`、`Image`。默认值：`HTML`。在 Markdown 模式下，合并单元格会被拆分为独立单元格，并填充相同内容。 |
| `Chemical Structure Formula Format` (化学结构式格式) | Single-select / 单选      | No / 否         | Chemical structure output format. Supported options: `Image`. Default: `Image`. <br> 化学结构式输出格式。支持：`Image`。默认值：`Image`。 |
| `Enable Text Cross Page` (文字跨页拼接) | True / False | No / 否 | Merge text that spans across pages into a continuous paragraph. Default: `False`. <br> 将跨页文本合并为连续段落。默认值：`False`。 |
| `Enable Table Cross Page` (表格跨页拼接) | True / False | No / 否 | Merge tables that span across pages into a continuous table. Default: `False`. <br> 将跨页表格合并为连续表格。默认值：`False`。 |
| `Enable Title Level Recognition` (标题层级识别) | True / False | No / 否 | Recognize heading hierarchy such as H1/H2/H3. Default: `False`. <br> 识别标题层级结构，例如 H1/H2/H3。默认值：`False`。 |
| `Enable Inline Image` (行内图片还原) | True / False | No / 否 | Return images embedded in text paragraphs. Default: `True`. <br> 返回文字段落中的图片。默认值：`True`。 |
| `Enable Table Image` (表中图片还原) | True / False | No / 否 | Return images embedded in table cells. Default: `True`. <br> 返回表格单元格中的图片。默认值：`True`。 |
| `Enable Image Understanding` (图片理解) | True / False | No / 否 | Perform semantic understanding and structured description for images in the document. Default: `True`. <br> 对文档中的图片进行语义理解和结构化描述。默认值：`True`。 |
| `Keep Header Footer` (保留页眉页脚) | True / False | No / 否 | Keep page headers and footers instead of filtering them out. Default: `False`. <br> 保留页眉页脚而不是默认过滤掉。默认值：`False`。 |
| `Enable Page Rotation` (页面方向矫正) | True / False | No / 否 | Turn sideways or upside-down pages upright before parsing. Coordinates still refer to the original page. Default: `False`. <br> 解析前先把横置或倒置的页面转正，适合扫描件和拍照文件。坐标仍以原页面为准，JSON 每页的 `orientation` 里有旋转角度。默认值：`False`。 |
| `Enable Word Tracing` (字符级回溯) | True / False | No / 否 | Add the coordinates of every character (`chars`) to the text blocks of `json_str`. Always returns JSON, several times larger. Default: `False`. <br> 在 `json_str` 的文本块里返回每个字符的坐标（`chars`）。开启后总会输出 JSON，体积增大数倍。默认值：`False`。 |

#### Output Variables / 输出变量

The node exposes the following output variables:

节点暴露以下输出变量：

**`markdown`** `string` — The parsed document content in Markdown format, preserving the original layout structure including headings, tables, lists, formulas, and images.

解析后的文档内容（Markdown 格式），保留原始版面结构，包括标题、表格、列表、公式和图片。

**`json_str`** `string` — The parsed document content in JSON string format, containing structured data for document
elements such as text blocks, tables, formulas, images, coordinates, and page information. Suitable for advanced
downstream processing in a Code node after JSON parsing.

解析后的文档内容（JSON 字符串格式），包含文本块、表格、公式、图片、坐标位置、页码等结构化信息。适合在代码节点中解析后做高级处理。

开启字符级回溯后，`chars` 的每一项是 `[start, end, x1, y1, x2, y2]`：前两个数是块内 `content` 的半开区间（按 UTF-16 计数），后四个数是以 `page_size` 像素为单位的框。没有 `chars` 的块表示没有逐字坐标，请改用块的 `bbox`。接大模型节点时请用 `markdown`，不要用 `json_str`，逐字坐标会消耗大量 token。带逐字坐标的 JSON 超过 4 MB（文字密集的文档约 100 页）时，会以文件形式放在 `files` 里，`json_str` 则不含逐字坐标。

OXR Free API 会忽略页面方向矫正和字符级回溯；私有化部署需要自身支持。

**`text`** / **`files`** — Dify built-in variables, not populated by this plugin.

Dify 内置变量，本插件不填充这两个变量。

### Check Usage / 查询用量

Add the **SoMark > SoMark Usage** tool to see the remaining pages and the pages each project used. Project ID, start date and end date are optional. It consumes no quota.

添加 **SoMark > SoMark 用量查询** 工具，可查看账户剩余页数和各项目已用页数；项目 ID、开始日期、结束日期可选。不消耗额度，API Key 和浏览器授权两种方式都可使用。

## Retries and Errors / 重试与常见错误

- Every submission carries an `Idempotency-Key`. Rate limits (codes 1101 / 1124), HTTP 429 / 5xx and network errors are retried with backoff using the same key, so a retry never creates a second task or charges twice. Status checks tolerate a few temporary failures in a row.

  每次提交都带 `Idempotency-Key`。遇到限流（错误码 1101 / 1124）、HTTP 429 / 5xx 和网络错误时，插件用同一个幂等键退避重试，不会重复建任务或重复扣费。轮询任务状态时，可容忍连续数次临时失败。
- One invocation finishes within about 570 seconds, inside the plugin's 600-second limit. Very large documents may need to be split.

  单次调用约 570 秒内结束，在插件 600 秒上限之内。特别大的文档可能需要拆分。

| Message / 提示 | What to do / 处理方法 |
| :--- | :--- |
| This API key is not bound to a project / API Key 还没有绑定项目 | Choose a project for the key in the SoMark workbench. / 到 SoMark 工作台为该 Key 选择项目。 |
| The project of this API key is no longer available / 所属项目已不可用 | Use another API key. / 换一个 API Key。 |
| Invalid or missing API key (1107) / API Key 无效或缺失 | Check the API Key in the plugin settings. / 检查插件配置里的 API Key。 |
| Insufficient page balance (1108 / 1123) / 页数余额不足 | Top up in the SoMark workbench. / 到 SoMark 工作台充值。 |
| SoMark is busy (rate limit) / SoMark 当前繁忙 | Retry later or lower the workflow concurrency. / 稍后重试或降低工作流并发。 |
| The OXR Free API does not take … / OXR Free API 不支持… | Use a supported file within 10 MB / 20 pages, or switch to the SoMark API. / 换用限制内的文件，或改用 SoMark API。 |

## Privacy / 隐私

This plugin sends the file you parse, the options you choose and your credential to the SoMark service selected in the plugin settings, and to no one else. See the plugin's [privacy policy](https://github.com/langgenius/dify-official-plugins/blob/main/tools/somark/PRIVACY.md), and the SoMark policy of the site you use: [China site](https://docs.somark.cn/privacy-policy) | [International site](https://somark.ai/privacy-policy).

本插件只把待解析的文件、所选参数和凭据发送到你在插件配置里选择的 SoMark 服务，不会发给其他任何一方。详见插件的[隐私政策](https://github.com/langgenius/dify-official-plugins/blob/main/tools/somark/PRIVACY.md)，以及所用站点的 SoMark 隐私政策：[国内站](https://docs.somark.cn/privacy-policy) | [国外站](https://somark.ai/privacy-policy)。

## Credits / 致谢

This plugin interacts with the [SoMark](https://somark.ai).

本插件基于 [SoMark](https://somark.ai) 构建。
