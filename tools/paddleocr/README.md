# PaddleOCR Dify Plugin

## Overview

**[PaddleOCR](https://github.com/PaddlePaddle/PaddleOCR) is an industry-leading, production-ready OCR and document AI engine, offering end-to-end solutions from text extraction to intelligent document understanding.** This plugin provides several capabilities from PaddleOCR, including text recognition, document parsing, and more.

## Configuration

### 1. Get the PaddleOCR plugin from Plugin Marketplace

Open the Plugin Marketplace, search for the PaddleOCR plugin, and install it to integrate it with your application.

### 2. Fill in the configuration in Dify

For hosted models, get an AI Studio access token from the [AI Studio Access Token page](https://aistudio.baidu.com/account/accessToken), then enter it in the plugin settings.

The optional **Base URL** setting is only needed when requests must pass through a custom gateway. Leave it empty to use the official PaddleOCR service.

For **PaddleOCR-VL-1.8 (Self-hosted)**, deploy the [PaddleOCR-VL-1.8 pipeline](https://paddlepaddle.github.io/PaddleX/3.8/en/pipeline_usage/tutorials/ocr_pipelines/PaddleOCR-VL.html) and enter its service URL in **Self-hosted PaddleOCR-VL URL**. Dify must be able to reach both `/health` and `/layout-parsing` at that address. If your gateway requires a Bearer token, enter it in **Self-hosted Access Token**. In the **Large Model Document Parsing** tool, select **PaddleOCR-VL-1.8 (Self-hosted)**.

### 3. Use the plugin

You can use the PaddleOCR plugin in the following application types. 

#### Chatflow / Workflow applications

Both Chatflow and Workflow applications support adding a PaddleOCR tool node.

#### Agent applications

Add a PaddleOCR tool in the Agent application, and then enter commands to call the tool.

The `file` input accepts images and PDFs uploaded to Dify. The runtime also accepts URL and Base64 strings for existing workflows.

## Supported capabilities

| Tool | Supported models |
| --- | --- |
| Text Recognition | `PP-OCRv6` (default), `PP-OCRv5`, `PP-OCRv5-latin` |
| Document Parsing | `PP-StructureV3` |
| Large Model Document Parsing | `PaddleOCR-VL-1.8` (AI Studio default), `PaddleOCR-VL-1.6`, `PaddleOCR-VL-1.5`, `PaddleOCR-VL`, `PaddleOCR-VL-1.8` (self-hosted) |

AI Studio models accept an optional PDF page range such as `2,4-6`. Self-hosted PaddleOCR-VL-1.8 processes the entire file. Both document parsing tools can skip Markdown image resources and return an additional DOCX file alongside the Markdown and JSON results.

The document parsing tools also expose the layout score threshold, bounding-box expansion ratio, and overlapping-box merge mode (`large`, `small`, or `union`). All three tools accept **Advanced API Options (JSON)**. Use this field for per-class layout settings, PaddleOCR-VL `vlmExtraArgs`, or self-hosted VL-1.8 options such as `useLayoutDeform`. Advanced values override named options. Fields such as `file`, `model`, and `pageRanges` belong to the tool itself.

For example, the following advanced value applies per-class layout thresholds and PaddleOCR-VL resolution controls:

```json
{
  "layoutThreshold": {"0": 0.45, "2": 0.48},
  "vlmExtraArgs": {
    "ocr_min_pixels": 3136,
    "ocr_max_pixels": 4014080
  }
}
```

See the [PaddleOCR official API documentation](https://www.paddleocr.ai/latest/en/version3.x/inference_deployment/serving/paddleocr_official_api/cli.html) for the hosted service model matrix and request behavior.

## Credits

This plugin is powered by [PaddleOCR](https://github.com/PaddlePaddle/PaddleOCR).
