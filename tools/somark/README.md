# SoMark

SoMark is a DocAI that can convert diverse documents—such as PDFs, images, and more—into structured Markdown or JSON. It is designed to work seamlessly across all scenarios.

It breaks the traditional trade-off between accuracy, speed, and cost, delivering precise document parsing in milliseconds with minimal hardware resources.

The resulting structured data is AI-native, ready to power LLM training, enhance RAG systems, and enable intelligent agents.

## Key Advantages

SoMark pioneers the proprietary "OXR" algorithm, extending traditional OCR (Optical Character Recognition) into Optical Everything Recognition.

From basic layout segmentation and reading-order recovery to complex elements such as tables, formulas, images, and even chemical notations, every component can be accurately extracted and reconstructed. The output is a complete, highly structured representation of the document.

![](./_assets/somark-features.png)

Built on this powerful OXR algorithm, SoMark achieves the perfect balance of accuracy, speed, and cost:

- **Accurate**: Ultra-fine granularity—coordinate-traceable parsing for 21 document element types
- **Fast**: Exceptional performance—parsing 100 pages in as little as 5 seconds
- **Economical**: Robust efficiency—private deployment can start with just a single RTX 3090

SoMark delivers strong general-purpose recognition capability. A single API call handles document parsing across all formats and scenarios.

### Supported Industries & Use Cases

- **Finance**: research reports, financial statements, prospectuses
- **Research**: academic papers, programming books, patent documents
- **Education**: exam papers, workbooks, textbooks, scanned books
- **Manufacturing**: forms, industrial manuals, engineering drawings
- **Legal**: regulations, contracts, industry standards
- **Others**: white papers, PPTs, handwritten notes, vertical text, magazines, newspapers

### Supported File Formats

- **PDF & Images**: PDF, PNG, JPG/JPEG, BMP, TIFF, JP2, DIB, PPM, PGM, PBM, GIF, HEIC/HEIF, WEBP, XPM, TGA, DDS, XBM
- **Office Documents**: DOC, DOCX, PPT, PPTX, XLS, XLSX

## Features

- **Image Understanding**: Comprehensively understands image content and generates accurate descriptions for pictures within documents.
- **Embedded Image Restoration**: Recovers images embedded within text paragraphs and table cells, precisely presenting the original, complex information.
- **Watermark Resistance with Seal Recognition**: Removes watermark interference, identifies seals/stamps, and extracts clean, pure content.
- **Heading Hierarchy Recognition**: Recognizes and extracts the hierarchy of headings in a document.
- **Cross-Page Table Patching**: Merges tables that span multiple pages, preserving the structure of the original document.
- **Cross-Page Text Patching**: Merges text that spans multiple pages, preserving the original document structure.
- **Page Rotation**: Turns sideways or upside-down pages upright before parsing. Off by default.
- **Word Tracing**: Returns the coordinates of every character in the JSON, for locating and highlighting text in the original. Off by default.

## Next Steps and To-Do List

### New Advanced Features
- Auto Table Rotation
- Statistical Charts to Tables
- Multilingual Recognition & Parsing

## Getting Started

### Configuration Steps

1.  Log into your Dify platform.
2.  Go to **"Tools" -> "Plugin Market"**, search for the **"SoMark"** plugin and add it.
3.  Configure the SoMark plugin parameters:

    *   **Base URL** (required): The address of the SoMark service.

        - For SoMark API, fill in `https://somark.cn/api/v1` (China site) or `https://somark.ai/api/v1` (international site).
        - For a private deployment, fill in your SoMark service Base URL (e.g. `https://somark.your-domain.com/api/v1`). The URL must start with `http://` or `https://`.
        - For the OXR Free API, choose **OXR Free API** (`https://free-oxr.somark.cn/api/v1`). No API Key is needed. Each file may be up to 10 MB and 20 pages, and only PDF, PNG, JPG, JPEG, BMP, TIF, TIFF and WebP are accepted; a file over these limits is refused before upload, never truncated.
        - SoMark official addresses (somark.cn, somark.ai, somark.tech) must use `https://`. An official address entered as a custom URL is treated as the SoMark API.

    *   **API Key**:

        - **Required** when using **SoMark API**. The plugin will validate your key against the SoMark service when you save.
        - **Not used** by the OXR Free API: even if filled in, it is never sent there.
        - **Optional** for a private deployment (leave it blank if the deployment does not require authentication). When left blank, no `api_key` field is sent at all.
        - *No API Key?* Get 1000 free pages: [China site](https://somark.cn/workbench/purchase) | [International site](https://somark.ai/studio/purchase)

4.  Save your configuration.

![](./_assets/somark-credential-config.png)

### Sign in with SoMark (no API Key to copy)

Instead of an API Key you can authorize the plugin in your browser. This is for the SoMark API only; the OXR Free API and private deployments keep using the Base URL and API Key form above.

1.  In the plugin settings, open **Setup OAuth client** (needed once per workspace), choose your **SoMark site** (China site or International site) and click **Save and authorize**.
2.  On the SoMark page, sign in, choose a project and confirm. The page sends you back to Dify.

Parsing and usage then count against the project you chose. Finish within 5 minutes, in the same browser. A self-hosted Dify must set `CONSOLE_API_URL` and be reachable over `https://` (`http://` works on `localhost`, or on a callback address registered with SoMark). The authorization lasts at most 30 days; you can revoke it in the SoMark workbench under app authorizations.

### Usage in Workflow

#### Step 1: Add the SoMark Document Parser Tool Node

In your Dify workflow, click **"+"** to add a new node, select **"Tools"**, then find and add the **SoMark > SoMark Document Parser** node.

![](./_assets/add-somark-tool-node.png)

#### Step 2: Configure Input Variables

In the **SoMark Document Parser** node panel, configure the **File** input:

- Click the variable icon **`{x}`** in the **File** input field.
- Select the file variable you defined in the upstream node.

For more parameters (such as output format and feature toggles), see **Input Parameters** below.

**Note**:

- The API Key and Base URL are automatically injected from the plugin configuration — you do **not** need to enter them manually in the node.
- On a self-hosted Dify, tool nodes run inside the plugin runtime (plugin-daemon). Ensure it can reach the configured Base URL (network egress / proxy / DNS).

![](./_assets/input-variables-config.png)

#### Step 3: Reference the Output in Downstream Nodes

After the node executes, its output variables become available for all downstream nodes (e.g., LLM, Text Splitter, Code node). Click **`{x}`** in any downstream node's input field and select from the SoMark node's output variables.

#### Input Parameters

| Parameter | Type | Required | Description |
| :--- | :--- | :--- | :--- |
| `File` | File | Yes | Supported files: PDF, PNG, JPG, JPEG, BMP, TIFF, JP2, DIB, PPM, PGM, PBM, GIF, HEIC, HEIF, WEBP, XPM, TGA, DDS, XBM, DOC, DOCX, PPT, PPTX, XLS, XLSX. Max 200 MB / 300 pages. |
| `Output Formats` | Single-select | No | Select the output format. Supported options: `Markdown`, `JSON`, `Both "Markdown" and "JSON"`. Default: `Both "Markdown" and "JSON"`. |
| `Image Format` | Single-select | No | Image output format. Supported options: `URL`, `Base64`, `None`. Default: `URL`. |
| `Formula Format` | Single-select | No | Formula output format. Supported options: `LaTeX`, `MathML`, `ASCII`. Default: `LaTeX`. |
| `Table Format` | Single-select | No | Table output format. Supported options: `HTML`, `Markdown`, `Image`. Default: `HTML`. In Markdown mode, merged cells are expanded into individual cells with duplicated content. |
| `Chemical Structure Formula Format` | Single-select | No | Chemical structure output format. Supported options: `Image`. Default: `Image`. |
| `Enable Text Cross Page` | True / False | No | Merge text that spans across pages into a continuous paragraph. Default: `False`. |
| `Enable Table Cross Page` | True / False | No | Merge tables that span across pages into a continuous table. Default: `False`. |
| `Enable Title Level Recognition` | True / False | No | Recognize heading hierarchy such as H1/H2/H3. Default: `False`. |
| `Enable Inline Image` | True / False | No | Return images embedded in text paragraphs. Default: `True`. |
| `Enable Table Image` | True / False | No | Return images embedded in table cells. Default: `True`. |
| `Enable Image Understanding` | True / False | No | Perform semantic understanding and structured description for images in the document. Default: `True`. |
| `Keep Header Footer` | True / False | No | Keep page headers and footers instead of filtering them out. Default: `False`. |
| `Enable Page Rotation` | True / False | No | Turn sideways or upside-down pages upright before parsing. Turn it on for scans and photos whose pages are not upright. Coordinates still refer to the original page; `orientation` of each page in the JSON has the angle. Default: `False`. |
| `Enable Word Tracing` | True / False | No | Add the coordinates of every character (`chars`) to the text blocks of `json_str`. Always returns JSON, several times larger. Default: `False`. |

#### Output Variables

The node exposes the following output variables:

**`markdown`** `string` — The parsed document content in Markdown format, preserving the original layout structure including headings, tables, lists, formulas, and images.

**`json_str`** `string` — The parsed document content in JSON string format, containing structured data for document elements such as text blocks, tables, formulas, images, coordinates, and page information. Suitable for advanced downstream processing in a Code node after JSON parsing.

With `Enable Word Tracing` on, each item of `chars` is `[start, end, x1, y1, x2, y2]`: a UTF-16 half-open range in the `content` of the block, and its box in `page_size` pixels. A block without `chars` has no character boxes; use its `bbox`. Give `markdown`, not `json_str`, to an LLM node, as the boxes use many tokens. When the traced JSON is over 4 MB (roughly 100 dense pages), it is returned as a file in `files`, and `json_str` leaves the boxes out.

The OXR Free API ignores both switches. A private deployment must support them itself.

**`text`** / **`files`** — Dify built-in variables, not populated by this plugin.

### Check Usage

Add the **SoMark > SoMark Usage** tool to see the remaining pages of the account and the pages each project used. It accepts an optional project ID, start date and end date, and consumes no quota. It works with an API Key or with the browser authorization.

## Retries and Errors

- Every submission carries an `Idempotency-Key`. Rate limits (codes 1101 / 1124), HTTP 429 / 5xx and network errors are retried with backoff using the same key, so a retry never creates a second task or charges twice. Status checks tolerate a few temporary failures in a row.
- One invocation finishes within about 570 seconds, inside the plugin's 600-second limit. Very large documents may need to be split.

| Message | What to do |
| :--- | :--- |
| This API key is not bound to a project | Choose a project for the key in the SoMark workbench. |
| The project of this API key is no longer available | Use another API key. |
| Invalid or missing API key (1107) | Check the API Key in the plugin settings. |
| Insufficient page balance (1108 / 1123) | Top up in the SoMark workbench. |
| SoMark is busy (rate limit) | Retry later or lower the workflow concurrency. |
| The OXR Free API does not take … | Use a supported file within 10 MB / 20 pages, or switch to the SoMark API. |

## Setup
1. Install this plugin from the Dify Marketplace.
2. Connect SoMark: either authorize in the browser (see **Sign in with SoMark**), or prepare a Base URL and an API Key (no key needed for the OXR Free API).
3. Add the authorization or the credentials in the plugin settings.
4. Save the configuration.

## Usage
Add the SoMark tools to an agent or workflow, fill in the required inputs, and run the node to call the upstream service.

## Privacy
This plugin sends the file you parse, the options you choose and your credential to the SoMark service selected in the plugin settings, and to no one else. See the plugin's [privacy policy](https://github.com/langgenius/dify-official-plugins/blob/main/tools/somark/PRIVACY.md), and the SoMark policy of the site you use: [China site](https://docs.somark.cn/privacy-policy) | [International site](https://somark.ai/privacy-policy).
