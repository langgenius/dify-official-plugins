import base64
import json
import os
import sys
from unittest.mock import MagicMock

import pytest
import yaml

PLUGIN_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if PLUGIN_DIR not in sys.path:
    sys.path.insert(0, PLUGIN_DIR)

from dify_plugin.errors.tool import ToolProviderCredentialValidationError  # noqa: E402
from dify_plugin.file.file import File, FileType  # noqa: E402
from provider.paddleocr import PaddleocrProvider  # noqa: E402
from tools.document_parsing import (  # noqa: E402
    DocumentParsingTool,
    build_pp_structure_v3_options,
)
from tools.document_parsing_vl import (  # noqa: E402
    DocumentParsingVlTool,
    build_paddleocr_vl_options,
)
from tools.self_hosted import SELF_HOSTED_VL_MODEL  # noqa: E402
from tools.text_recognition import TextRecognitionTool, build_ocr_options  # noqa: E402
from tools.utils import (  # noqa: E402
    DOCX_MIME_TYPE,
    _parse_doc_parsing_result,
    _poll_job,
    _response_data,
    _submit_job,
    call_paddleocr_api,
    download_image_from_url,
    extract_base_url,
    get_api_client_config,
    iter_docx_exports,
    normalize_file_input,
    render_document_markdown,
    replace_markdown_image_paths,
    validate_model,
)


def make_file(
    content: bytes,
    *,
    filename: str,
    mime_type: str | None,
    extension: str | None,
    file_type: FileType = FileType.DOCUMENT,
) -> File:
    file = File(
        url=f"https://example.com/files/{filename}",
        mime_type=mime_type,
        filename=filename,
        extension=extension,
        type=file_type,
    )
    file._blob = content
    return file


def test_file_upload_is_base64_encoded():
    file = make_file(
        b"image-bytes",
        filename="receipt.png",
        mime_type="image/png",
        extension=".png",
        file_type=FileType.IMAGE,
    )

    input_value, is_temp_file, file_type_code = normalize_file_input(file, "auto")

    # New implementation saves to temp file for SDK
    assert os.path.exists(input_value)
    assert is_temp_file is True
    assert file_type_code == 1
    # Clean up
    os.unlink(input_value)


def test_pdf_file_upload_infers_file_type():
    file = make_file(
        b"%PDF-1.7",
        filename="invoice.pdf",
        mime_type="application/pdf",
        extension=".pdf",
    )

    input_value, is_temp_file, file_type_code = normalize_file_input(file, "auto")

    # New implementation saves to temp file for SDK
    assert os.path.exists(input_value)
    assert is_temp_file is True
    assert file_type_code == 0
    # Clean up
    os.unlink(input_value)


def test_image_file_upload_infers_file_type_from_filename_when_mime_type_missing():
    file = make_file(
        b"image-bytes",
        filename="scan.webp",
        mime_type=None,
        extension=None,
        file_type=FileType.IMAGE,
    )

    input_value, is_temp_file, file_type_code = normalize_file_input(file, None)

    # New implementation saves to temp file for SDK
    assert os.path.exists(input_value)
    assert is_temp_file is True
    assert file_type_code == 1
    # Clean up
    os.unlink(input_value)


def test_explicit_file_type_overrides_inference():
    file = make_file(
        b"image-bytes",
        filename="scan.png",
        mime_type="image/png",
        extension=".png",
        file_type=FileType.IMAGE,
    )

    input_value, is_temp_file, file_type_code = normalize_file_input(file, "pdf")

    # New implementation saves to temp file for SDK
    assert os.path.exists(input_value)
    assert is_temp_file is True
    assert file_type_code == 0
    # Clean up
    os.unlink(input_value)


def test_legacy_file_string_is_passed_through():
    input_value, is_temp_file, file_type_code = normalize_file_input(
        "https://example.com/scan.pdf", "auto"
    )

    assert input_value == "https://example.com/scan.pdf"
    assert is_temp_file is False
    assert file_type_code is None


def test_missing_file_input_raises_clear_error():
    with pytest.raises(RuntimeError, match="File is not provided."):
        normalize_file_input(None, "auto")


def test_option_builders_preserve_official_camel_case_keys():
    assert build_ocr_options(
        {
            "file": "ignored",
            "pageRanges": "ignored",
            "useDocUnwarping": True,
            "textRecScoreThresh": 0.5,
        }
    ) == {"useDocUnwarping": True, "textRecScoreThresh": 0.5}

    assert build_pp_structure_v3_options(
        {
            "markdownIgnoreLabels": "header, footer",
            "returnMarkdownImages": False,
            "outputFormats": "docx",
        }
    ) == {
        "markdownIgnoreLabels": ["header", "footer"],
        "returnMarkdownImages": False,
        "outputFormats": ["docx"],
    }

    assert build_paddleocr_vl_options(
        {
            "promptLabel": "undefined",
            "useLayoutDetection": True,
            "outputFormats": "none",
        }
    ) == {"useLayoutDetection": True}


def test_extra_options_override_named_options_and_support_structured_values():
    assert build_pp_structure_v3_options(
        {
            "layoutThreshold": 0.5,
            "layoutMergeBboxesMode": "large",
            "extraOptions": json.dumps(
                {
                    "layoutThreshold": {"0": 0.45},
                    "layoutUnclipRatio": [1.2, 1.5],
                    "layoutMergeBboxesMode": {"0": "small"},
                }
            ),
        }
    ) == {
        "layoutThreshold": {"0": 0.45},
        "layoutUnclipRatio": [1.2, 1.5],
        "layoutMergeBboxesMode": {"0": "small"},
    }

    assert build_paddleocr_vl_options(
        {
            "extraOptions": {
                "vlmExtraArgs": {"ocr_min_pixels": 3136},
            }
        }
    ) == {"vlmExtraArgs": {"ocr_min_pixels": 3136}}


@pytest.mark.parametrize("value", ["not-json", "[]", "1"])
def test_extra_options_reject_invalid_or_non_object_json(value):
    with pytest.raises(RuntimeError, match="extraOptions"):
        build_ocr_options({"extraOptions": value})


@pytest.mark.parametrize(
    "value",
    ['{"temperature": NaN}', '{"temperature": Infinity}', {"temperature": float("nan")}],
)
def test_extra_options_reject_non_finite_numbers(value):
    with pytest.raises(RuntimeError, match="valid JSON values"):
        build_ocr_options({"extraOptions": value})


@pytest.mark.parametrize("reserved_key", ["file", "fileUrl", "model", "pageRanges", "batchId"])
def test_extra_options_reject_transport_fields(reserved_key):
    with pytest.raises(RuntimeError, match="transport-level"):
        build_ocr_options({"extraOptions": json.dumps({reserved_key: "value"})})


@pytest.mark.parametrize(
    ("parameters", "message"),
    [
        ({"layoutThreshold": 1.1}, "layoutThreshold"),
        ({"layoutUnclipRatio": 0}, "layoutUnclipRatio"),
        ({"layoutUnclipRatio": {"0": [1.2, 1.5]}}, "layoutUnclipRatio"),
        ({"layoutMergeBboxesMode": "invalid"}, "layoutMergeBboxesMode"),
    ],
)
def test_layout_option_validation(parameters, message):
    with pytest.raises(RuntimeError, match=message):
        build_pp_structure_v3_options(parameters)


@pytest.mark.parametrize(
    ("parameters", "message"),
    [
        ({"topP": 0}, "topP"),
        ({"temperature": -0.1}, "temperature"),
        ({"repetitionPenalty": 0}, "repetitionPenalty"),
        ({"minPixels": 0}, "minPixels"),
        ({"minPixels": 200, "maxPixels": 100}, "minPixels cannot"),
        ({"extraOptions": '{"vlmExtraArgs": []}'}, "vlmExtraArgs"),
    ],
)
def test_vl_option_validation(parameters, message):
    with pytest.raises(RuntimeError, match=message):
        build_paddleocr_vl_options(parameters)


def test_submit_url_sends_page_ranges_at_job_level(monkeypatch):
    response = MagicMock(status_code=200)
    response.json.return_value = {"data": {"jobId": "job-url"}}
    post = MagicMock(return_value=response)
    monkeypatch.setattr("requests.post", post)

    job_id = _submit_job(
        model="PP-OCRv6",
        file_url="https://example.com/report.pdf",
        file_path=None,
        options={"useDocUnwarping": True},
        base_url="https://paddle.example.com",
        headers={"Authorization": "Bearer token"},
        page_ranges=" 2,4-6 ",
    )

    assert job_id == "job-url"
    request_body = post.call_args.kwargs["json"]
    assert request_body["pageRanges"] == "2,4-6"
    assert request_body["optionalPayload"] == {"useDocUnwarping": True}
    assert "pageRanges" not in request_body["optionalPayload"]


def test_submit_file_sends_page_ranges_as_multipart_field(monkeypatch, tmp_path):
    input_file = tmp_path / "report.pdf"
    input_file.write_bytes(b"%PDF-1.7")
    response = MagicMock(status_code=200)
    response.json.return_value = {"data": {"jobId": "job-file"}}
    post = MagicMock(return_value=response)
    monkeypatch.setattr("requests.post", post)

    job_id = _submit_job(
        model="PP-StructureV3",
        file_url=None,
        file_path=str(input_file),
        options={"returnMarkdownImages": False},
        base_url="https://paddle.example.com",
        headers={"Authorization": "Bearer token"},
        page_ranges="1-3",
    )

    assert job_id == "job-file"
    request_data = post.call_args.kwargs["data"]
    assert request_data["pageRanges"] == "1-3"
    assert json.loads(request_data["optionalPayload"]) == {"returnMarkdownImages": False}


def test_base_url_accepts_full_jobs_endpoint_and_gateway_prefix():
    assert extract_base_url("https://paddleocr.aistudio-app.com/api/v2/ocr/jobs/") == (
        "https://paddleocr.aistudio-app.com"
    )
    assert extract_base_url("https://example.com/gateway/api/v2/ocr/jobs") == (
        "https://example.com/gateway"
    )
    assert get_api_client_config(
        " token ", base_url="https://example.com/gateway/api/v2/ocr/jobs"
    ) == {
        "token": "token",
        "base_url": "https://example.com/gateway",
        "headers": {
            "Authorization": "Bearer token",
            "Client-Platform": "dify",
        },
    }


@pytest.mark.parametrize("token", ["", "   ", None])
def test_api_client_rejects_empty_access_token(token):
    with pytest.raises(RuntimeError, match="access token must be provided"):
        get_api_client_config(token)


def test_response_data_rejects_nonzero_api_code():
    response = MagicMock(status_code=200, text="")
    response.json.return_value = {"code": 17, "data": {"errorMsg": "quota exhausted"}}

    with pytest.raises(RuntimeError, match=r"code 17.*quota exhausted"):
        _response_data(response, operation="Job submission")


def test_response_data_preserves_legacy_flat_payload():
    response = MagicMock(status_code=200, text="")
    response.json.return_value = {"jobId": "legacy-job"}

    assert _response_data(response, operation="Job submission") == {"jobId": "legacy-job"}


def test_model_validation_rejects_cross_task_and_unknown_models():
    validate_model("PP-OCRv6", is_document_parsing=False)
    validate_model("PaddleOCR-VL-1.6", is_document_parsing=True)

    with pytest.raises(RuntimeError, match="Unsupported OCR model"):
        validate_model("PaddleOCR-VL-1.6", is_document_parsing=False)
    with pytest.raises(RuntimeError, match="Unsupported document parsing model"):
        validate_model("HPD-Parsing", is_document_parsing=True)


def test_vl18_model_option_submits_document_job(monkeypatch):
    tool_yaml = load_tool_yaml("document_parsing_vl")
    model_parameter = next(param for param in tool_yaml["parameters"] if param["name"] == "model")
    model = model_parameter["default"]
    assert model == "PaddleOCR-VL-1.8"
    assert {"PaddleOCR-VL-1.8", "PaddleOCR-VL-1.6"} <= {
        option["value"] for option in model_parameter["options"]
    }

    response = MagicMock(status_code=200)
    response.json.return_value = {"data": {"jobId": "job-vl18"}}
    post = MagicMock(return_value=response)
    monkeypatch.setattr("requests.post", post)
    monkeypatch.setattr("tools.utils._poll_job", lambda *_: ([], {}))

    call_paddleocr_api(
        model=model,
        file_url="https://example.com/report.pdf",
        file_path=None,
        options={"returnMarkdownImages": False},
        client_config={"base_url": "https://paddle.example.com", "headers": {}},
        is_document_parsing=True,
    )

    assert post.call_args.kwargs["json"] == {
        "fileUrl": "https://example.com/report.pdf",
        "model": "PaddleOCR-VL-1.8",
        "optionalPayload": {"returnMarkdownImages": False},
    }


def test_poll_rejects_unknown_job_state(monkeypatch):
    response = MagicMock(status_code=200, text="")
    response.json.return_value = {"code": 0, "data": {"state": "paused"}}
    monkeypatch.setattr("requests.get", MagicMock(return_value=response))

    with pytest.raises(RuntimeError, match="Unknown or missing job state"):
        _poll_job("job-id", "https://example.com", {}, max_wait_time=1)


@pytest.mark.parametrize(
    "result_field",
    [
        {"resultUrl": {"jsonUrl": "https://example.com/result.jsonl"}},
        {"resultJsonUrl": "https://example.com/result.jsonl"},
    ],
)
def test_poll_accepts_current_and_legacy_result_urls(monkeypatch, result_field):
    status_response = MagicMock(status_code=200, text="")
    status_response.json.return_value = {
        "code": 0,
        "data": {"state": "done", **result_field},
    }
    result_response = MagicMock(
        status_code=200,
        text='{"result": {"ocrResults": []}}\n',
    )
    get = MagicMock(side_effect=[status_response, result_response])
    monkeypatch.setattr("requests.get", get)

    jsonl_data, status_data = _poll_job("job-id", "https://example.com", {}, max_wait_time=1)

    assert jsonl_data == [{"result": {"ocrResults": []}}]
    assert status_data["state"] == "done"
    result_response.raise_for_status.assert_called_once_with()


def test_image_download_checks_http_status(monkeypatch):
    response = MagicMock(content=b"image")
    get = MagicMock(return_value=response)
    monkeypatch.setattr("requests.get", get)

    assert download_image_from_url("https://example.com/image.png") == b"image"
    response.raise_for_status.assert_called_once_with()


def test_failed_markdown_image_is_replaced_with_placeholder():
    markdown = '<p>Before</p><img src="images/chart.jpg"><p>After</p>'

    assert replace_markdown_image_paths(markdown, {}, ["images/chart.jpg"]) == (
        "<p>Before</p>[Image unavailable]<p>After</p>"
    )


def test_markdown_image_replacement_does_not_change_non_image_content():
    upload_response = MagicMock(preview_url="https://example.com/preview.png")
    markdown = (
        '<img src="images/chart.jpg">\n<a src="images/chart.jpg">link</a>\n`src="images/chart.jpg"`'
    )

    assert replace_markdown_image_paths(markdown, {"images/chart.jpg": upload_response}) == (
        '<img src="https://example.com/preview.png">\n'
        '<a src="images/chart.jpg">link</a>\n'
        '`src="images/chart.jpg"`'
    )


def test_document_markdown_uploads_each_image_once(monkeypatch):
    monkeypatch.setattr("tools.utils.download_image_from_url", lambda _url: b"image")
    upload_response = MagicMock(preview_url="https://example.com/preview.png")
    tool = MagicMock()
    tool.session.file.upload.return_value = upload_response
    result = {
        "pages": [
            {
                "markdown_text": '<img src="images/chart.jpg">',
                "markdown_images": {"images/chart.jpg": "https://example.com/chart.jpg"},
            },
            {
                "markdown_text": '<img src="images/chart.jpg">',
                "markdown_images": {"images/chart.jpg": "https://example.com/chart.jpg"},
            },
        ]
    }

    markdown = render_document_markdown(
        result,
        tool,
        image_filename_prefix="paddleocr_image",
    )

    assert markdown == (
        '<img src="https://example.com/preview.png">\n\n<img src="https://example.com/preview.png">'
    )
    tool.session.file.upload.assert_called_once_with(
        "paddleocr_image_0.jpg", b"image", "image/jpeg"
    )


def test_document_markdown_degrades_only_failed_image(monkeypatch):
    def fail_download(_url):
        raise RuntimeError("download failed")

    monkeypatch.setattr("tools.utils.download_image_from_url", fail_download)
    warning_logger = MagicMock()
    result = {
        "pages": [
            {
                "markdown_text": '<p>Parsed</p><img src="images/chart.jpg">',
                "markdown_images": {"images/chart.jpg": "https://example.com/chart.jpg"},
            }
        ]
    }

    markdown = render_document_markdown(
        result,
        MagicMock(),
        image_filename_prefix="paddleocr_image",
        warning_logger=warning_logger,
    )

    assert markdown == "<p>Parsed</p>[Image unavailable]"
    warning_logger.warning.assert_called_once()


def test_document_result_parser_preserves_exports():
    encoded_docx = base64.b64encode(b"docx-bytes").decode()
    result = _parse_doc_parsing_result(
        "job-id",
        [
            {
                "result": {
                    "layoutParsingResults": [
                        {
                            "markdown": {"text": "# Parsed", "images": {}},
                            "outputImages": {},
                            "exports": {"docx": {"content": encoded_docx}},
                        }
                    ]
                }
            }
        ],
    )

    assert result["pages"][0]["exports"] == {"docx": {"content": encoded_docx}}


def test_docx_export_decodes_base64_content():
    result = {
        "pages": [{"exports": {"docx": {"content": base64.b64encode(b"docx-bytes").decode()}}}]
    }

    assert list(iter_docx_exports(result, filename_prefix="paddleocr-document")) == [
        ("paddleocr-document.docx", b"docx-bytes")
    ]


def test_docx_export_downloads_presigned_url(monkeypatch):
    response = MagicMock(content=b"downloaded-docx")
    get = MagicMock(return_value=response)
    monkeypatch.setattr("requests.get", get)
    result = {"pages": [{"exports": {"docx": {"content": "https://example.com/export.docx"}}}]}

    assert list(iter_docx_exports(result, filename_prefix="paddleocr-document")) == [
        ("paddleocr-document.docx", b"downloaded-docx")
    ]
    response.raise_for_status.assert_called_once_with()


def test_malformed_docx_export_warns_and_does_not_fail():
    warning_logger = MagicMock()
    result = {"pages": [{"exports": {"docx": {"content": "not-base64"}}}]}

    assert (
        list(
            iter_docx_exports(
                result,
                filename_prefix="paddleocr-document",
                warning_logger=warning_logger,
            )
        )
        == []
    )
    warning_logger.warning.assert_called_once()


def invoke_tool_with_mocked_api(
    monkeypatch,
    tool_cls,
    credentials,
    parameters,
    *,
    document_exports=None,
):
    captured = {}

    def fake_api_call(**kwargs):
        captured["kwargs"] = kwargs
        # Return mock result dict (HTTP API returns dict, not SDK objects)
        if tool_cls == TextRecognitionTool:
            return {
                "job_id": "test-job",
                "pages": [
                    {
                        "pruned_result": {"rec_texts": ["hello", "world"]},
                        "ocr_image_url": None,
                    }
                ],
            }
        else:
            return {
                "job_id": "test-job",
                "pages": [
                    {
                        "markdown_text": "# Parsed",
                        "markdown_images": {},
                        "output_images": {},
                        "exports": document_exports or {},
                    }
                ],
            }

    def fake_cleanup(*args):
        captured["cleanup"] = args

    # Mock the HTTP API call
    import tools.utils as utils_module

    monkeypatch.setattr(utils_module, "call_paddleocr_api", fake_api_call)
    monkeypatch.setattr(utils_module, "base64_to_temp_file", lambda *args: "temp_file.png")
    monkeypatch.setattr(utils_module, "cleanup_temp_file", fake_cleanup)

    # Mock in the specific tool module (they import these directly from utils)
    if tool_cls == TextRecognitionTool:
        import tools.text_recognition as tr_module

        monkeypatch.setattr(tr_module, "call_paddleocr_api", fake_api_call)
        monkeypatch.setattr(tr_module, "cleanup_temp_file", fake_cleanup)
    elif tool_cls == DocumentParsingTool:
        import tools.document_parsing as dp_module

        monkeypatch.setattr(dp_module, "call_paddleocr_api", fake_api_call)
        monkeypatch.setattr(dp_module, "cleanup_temp_file", fake_cleanup)
    else:
        import tools.document_parsing_vl as dpv_module

        monkeypatch.setattr(dpv_module, "call_paddleocr_api", fake_api_call)
        monkeypatch.setattr(dpv_module, "cleanup_temp_file", fake_cleanup)

    tool = tool_cls.from_credentials(credentials)
    messages = list(tool._invoke(parameters))
    return captured, messages


def test_text_recognition_sends_normalized_file_to_api(monkeypatch):
    file = make_file(
        b"image-bytes",
        filename="receipt.png",
        mime_type="image/png",
        extension=".png",
        file_type=FileType.IMAGE,
    )

    captured, _ = invoke_tool_with_mocked_api(
        monkeypatch,
        TextRecognitionTool,
        {
            "aistudio_access_token": "token",
        },
        {"file": file, "fileType": "auto"},
    )

    # HTTP API receives file_path (temp file), not base64 directly
    assert "file_path" in captured["kwargs"]
    assert captured["kwargs"]["file_path"] == "temp_file.png"
    assert captured["kwargs"]["model"] == "PP-OCRv6"
    assert captured["kwargs"]["is_document_parsing"] is False
    assert captured["cleanup"] == ("temp_file.png", True)


def test_document_parsing_sends_normalized_file_to_api(monkeypatch):
    file = make_file(
        b"%PDF-1.7",
        filename="report.pdf",
        mime_type="application/pdf",
        extension=".pdf",
    )

    captured, _ = invoke_tool_with_mocked_api(
        monkeypatch,
        DocumentParsingTool,
        {
            "aistudio_access_token": "token",
        },
        {
            "file": file,
            "fileType": "auto",
            "pageRanges": "2,4-6",
            "markdownIgnoreLabels": "header, footer",
            "returnMarkdownImages": False,
            "outputFormats": "docx",
        },
    )

    assert "file_path" in captured["kwargs"]
    assert captured["kwargs"]["file_path"] == "temp_file.png"
    assert captured["kwargs"]["model"] == "PP-StructureV3"
    assert captured["kwargs"]["is_document_parsing"] is True
    assert captured["kwargs"]["page_ranges"] == "2,4-6"
    assert captured["kwargs"]["options"] == {
        "markdownIgnoreLabels": ["header", "footer"],
        "returnMarkdownImages": False,
        "outputFormats": ["docx"],
    }


@pytest.mark.parametrize(
    ("model_parameters", "expected_model"),
    [
        ({}, "PaddleOCR-VL-1.8"),
        ({"model": "PaddleOCR-VL-1.8"}, "PaddleOCR-VL-1.8"),
        ({"model": "PaddleOCR-VL-1.6"}, "PaddleOCR-VL-1.6"),
    ],
)
def test_document_parsing_vl_sends_normalized_file_to_api(monkeypatch, model_parameters, expected_model):
    file = make_file(
        b"image-bytes",
        filename="scan.jpg",
        mime_type="image/jpeg",
        extension=".jpg",
        file_type=FileType.IMAGE,
    )

    captured, _ = invoke_tool_with_mocked_api(
        monkeypatch,
        DocumentParsingVlTool,
        {
            "aistudio_access_token": "token",
        },
        {
            "file": file,
            "fileType": "auto",
            "pageRanges": "1-3",
            "promptLabel": "undefined",
            "useLayoutDetection": True,
            **model_parameters,
        },
    )

    assert "file_path" in captured["kwargs"]
    assert captured["kwargs"]["file_path"] == "temp_file.png"
    assert captured["kwargs"]["model"] == expected_model
    assert captured["kwargs"]["is_document_parsing"] is True
    assert captured["kwargs"]["page_ranges"] == "1-3"
    assert captured["kwargs"]["options"] == {"useLayoutDetection": True}


def test_vl18_parses_uploaded_pdf_with_self_hosted_api(monkeypatch):
    file = make_file(
        b"%PDF-1.7",
        filename="report.pdf",
        mime_type="application/pdf",
        extension=".pdf",
    )
    encoded_docx = base64.b64encode(b"docx-bytes").decode()
    encoded_image = base64.b64encode(b"image-bytes").decode()
    response = MagicMock(status_code=200)
    response.json.return_value = {
        "logId": "parse-123",
        "errorCode": 0,
        "result": {
            "layoutParsingResults": [
                {
                    "markdown": {
                        "text": '# Parsed\n<img src="imgs/chart.jpg">',
                        "images": {"imgs/chart.jpg": encoded_image},
                    },
                    "exports": {"docx": {"content": encoded_docx}},
                }
            ]
        },
    }
    post = MagicMock(return_value=response)
    monkeypatch.setattr("requests.post", post)
    upload = MagicMock(return_value=MagicMock(preview_url="https://example.com/chart.jpg"))
    tool = DocumentParsingVlTool.from_credentials(
        {
            "self_hosted_vl_url": "https://example.com/paddle/layout-parsing/",
            "self_hosted_vl_token": " gateway-token ",
        }
    )
    monkeypatch.setattr(tool, "session", MagicMock(file=MagicMock(upload=upload)))
    messages = list(
        tool._invoke(
            {
                "model": SELF_HOSTED_VL_MODEL,
                "file": file,
                "outputFormats": "docx",
                "extraOptions": '{"useLayoutDeform": true}',
            }
        )
    )

    assert post.call_args.args == ("https://example.com/paddle/layout-parsing",)
    assert post.call_args.kwargs["headers"] == {"Authorization": "Bearer gateway-token"}
    assert post.call_args.kwargs["json"] == {
        "file": base64.b64encode(b"%PDF-1.7").decode(),
        "fileType": 0,
        "outputFormats": ["docx"],
        "useLayoutDeform": True,
    }
    upload.assert_called_once_with("paddleocr_vl_image_0.jpg", b"image-bytes", "image/jpeg")
    assert messages[0].message.text == '# Parsed\n<img src="https://example.com/chart.jpg">'
    assert messages[1].message.blob == b"docx-bytes"
    assert messages[2].message.json_object == {
        "job_id": "parse-123",
        "pages": [
            {
                "markdown_text": '# Parsed\n<img src="imgs/chart.jpg">',
                "markdown_images": {"imgs/chart.jpg": encoded_image},
                "output_images": {},
            }
        ],
    }


def test_vl18_requires_service_url():
    tool = DocumentParsingVlTool.from_credentials({"aistudio_access_token": "token"})
    with pytest.raises(RuntimeError, match="Self-hosted PaddleOCR-VL URL"):
        list(tool._invoke({"model": SELF_HOSTED_VL_MODEL, "file": "https://example.com/doc.pdf"}))


def test_vl18_rejects_pdf_page_ranges():
    tool = DocumentParsingVlTool.from_credentials({"self_hosted_vl_url": "https://example.com"})
    with pytest.raises(RuntimeError, match="PDF page ranges require an AI Studio model"):
        list(
            tool._invoke(
                {
                    "model": SELF_HOSTED_VL_MODEL,
                    "file": "https://example.com/doc.pdf",
                    "pageRanges": "1-3",
                }
            )
        )


@pytest.mark.parametrize(
    ("tool_cls", "expected_filename"),
    [
        (DocumentParsingTool, "paddleocr-document.docx"),
        (DocumentParsingVlTool, "paddleocr-vl-document.docx"),
    ],
)
def test_document_tools_emit_docx_blob(monkeypatch, tool_cls, expected_filename):
    monkeypatch.setattr(
        tool_cls,
        "create_blob_message",
        lambda self, *, blob, meta: {"blob": blob, "meta": meta},
    )

    captured, messages = invoke_tool_with_mocked_api(
        monkeypatch,
        tool_cls,
        {"aistudio_access_token": "token"},
        {
            "file": "https://example.com/report.pdf",
            "fileType": "auto",
            "outputFormats": "docx",
        },
        document_exports={"docx": {"content": base64.b64encode(b"docx-bytes").decode()}},
    )

    blob_messages = [message for message in messages if isinstance(message, dict)]
    assert blob_messages == [
        {
            "blob": b"docx-bytes",
            "meta": {"filename": expected_filename, "mime_type": DOCX_MIME_TYPE},
        }
    ]
    assert captured["kwargs"]["options"]["outputFormats"] == ["docx"]


def load_tool_yaml(tool_name: str) -> dict:
    path = os.path.join(PLUGIN_DIR, "tools", f"{tool_name}.yaml")
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


@pytest.mark.parametrize(
    "tool_name", ["text_recognition", "document_parsing", "document_parsing_vl"]
)
def test_yaml_exposes_single_file_parameter_as_uploaded_file(tool_name):
    tool_yaml = load_tool_yaml(tool_name)
    parameters = {parameter["name"]: parameter for parameter in tool_yaml["parameters"]}

    assert parameters["file"]["type"] == "file"
    assert parameters["file"]["required"] is True
    assert "file_upload" not in parameters
    assert "URL or base64" in parameters["file"]["human_description"]["en_US"]
    assert "Dify uploaded" in parameters["file"]["human_description"]["en_US"]


@pytest.mark.parametrize(
    "tool_name", ["text_recognition", "document_parsing", "document_parsing_vl"]
)
def test_yaml_exposes_pdf_page_ranges(tool_name):
    tool_yaml = load_tool_yaml(tool_name)
    parameters = {parameter["name"]: parameter for parameter in tool_yaml["parameters"]}

    assert parameters["pageRanges"]["type"] == "string"
    assert parameters["pageRanges"]["required"] is False


def test_text_recognition_yaml_exposes_all_official_models():
    tool_yaml = load_tool_yaml("text_recognition")
    parameters = {parameter["name"]: parameter for parameter in tool_yaml["parameters"]}
    model = parameters["model"]

    assert model["default"] == "PP-OCRv6"
    assert [option["value"] for option in model["options"]] == [
        "PP-OCRv5",
        "PP-OCRv5-latin",
        "PP-OCRv6",
    ]


def test_document_parsing_vl_yaml_exposes_self_hosted_model():
    model = next(
        parameter
        for parameter in load_tool_yaml("document_parsing_vl")["parameters"]
        if parameter["name"] == "model"
    )
    assert SELF_HOSTED_VL_MODEL in {option["value"] for option in model["options"]}


@pytest.mark.parametrize(
    "tool_name", ["text_recognition", "document_parsing", "document_parsing_vl"]
)
def test_yaml_exposes_advanced_api_options(tool_name):
    tool_yaml = load_tool_yaml(tool_name)
    parameters = {parameter["name"]: parameter for parameter in tool_yaml["parameters"]}

    assert parameters["extraOptions"]["type"] == "string"
    assert parameters["extraOptions"]["required"] is False


@pytest.mark.parametrize("tool_name", ["document_parsing", "document_parsing_vl"])
def test_document_yaml_exposes_layout_controls(tool_name):
    tool_yaml = load_tool_yaml(tool_name)
    parameters = {parameter["name"]: parameter for parameter in tool_yaml["parameters"]}

    assert parameters["layoutThreshold"]["type"] == "number"
    assert parameters["layoutUnclipRatio"]["type"] == "number"
    assert [option["value"] for option in parameters["layoutMergeBboxesMode"]["options"]] == [
        "large",
        "small",
        "union",
    ]


@pytest.mark.parametrize("tool_name", ["document_parsing", "document_parsing_vl"])
def test_document_yaml_exposes_markdown_image_and_docx_controls(tool_name):
    tool_yaml = load_tool_yaml(tool_name)
    parameters = {parameter["name"]: parameter for parameter in tool_yaml["parameters"]}

    assert parameters["returnMarkdownImages"]["default"] is True
    assert parameters["outputFormats"]["default"] == "none"
    assert [option["value"] for option in parameters["outputFormats"]["options"]] == [
        "none",
        "docx",
    ]


def test_manifest_registers_file_input_tools():
    with open(os.path.join(PLUGIN_DIR, "manifest.yaml"), encoding="utf-8") as manifest_file:
        manifest = yaml.safe_load(manifest_file)

    assert manifest["plugins"]["tools"] == ["provider/paddleocr.yaml"]
    with open(os.path.join(PLUGIN_DIR, "provider", "paddleocr.yaml"), encoding="utf-8") as provider_file:
        provider = yaml.safe_load(provider_file)

    assert {
        "tools/text_recognition.yaml",
        "tools/document_parsing.yaml",
        "tools/document_parsing_vl.yaml",
    } <= set(provider["tools"])


def test_provider_validation_uses_latest_default_model(monkeypatch):
    captured = {}

    def fake_call(**kwargs):
        captured.update(kwargs)

    monkeypatch.setattr("provider.paddleocr.call_paddleocr_api", fake_call)
    provider = object.__new__(PaddleocrProvider)
    provider._validate_credentials({"aistudio_access_token": "token"})

    assert captured["model"] == "PP-OCRv6"
    assert captured["is_document_parsing"] is False


def test_provider_validation_accepts_self_hosted_service_without_ai_studio_token(monkeypatch):
    response = MagicMock(status_code=200)
    response.json.return_value = {"logId": "health-check", "errorCode": 0, "errorMsg": "Healthy"}
    get = MagicMock(return_value=response)
    post = MagicMock()
    monkeypatch.setattr("requests.get", get)
    monkeypatch.setattr("requests.post", post)

    provider = object.__new__(PaddleocrProvider)
    provider._validate_credentials({"self_hosted_vl_url": "http://ocr:8080/layout-parsing"})

    get.assert_called_once_with(
        "http://ocr:8080/health", headers={}, timeout=10, allow_redirects=False
    )
    post.assert_not_called()


@pytest.mark.parametrize("token", ["", "   ", None])
def test_provider_validation_rejects_empty_token(token):
    provider = object.__new__(PaddleocrProvider)
    with pytest.raises(ToolProviderCredentialValidationError, match="must be provided"):
        provider._validate_credentials({"aistudio_access_token": token})
