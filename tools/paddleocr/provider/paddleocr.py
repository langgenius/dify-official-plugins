from typing import Any

from dify_plugin import ToolProvider
from dify_plugin.errors.tool import ToolProviderCredentialValidationError
from tools.document_parsing import DocumentParsingTool  # noqa: F401
from tools.document_parsing_vl import DocumentParsingVlTool  # noqa: F401
from tools.self_hosted import check_self_hosted_service, get_self_hosted_config
from tools.text_recognition import TextRecognitionTool  # noqa: F401
from tools.utils import DEFAULT_OCR_MODEL, call_paddleocr_api, get_api_client_config


class PaddleocrProvider(ToolProvider):
    def _validate_credentials(self, credentials: dict[str, Any]) -> None:
        access_token = credentials.get("aistudio_access_token")
        has_access_token = isinstance(access_token, str) and bool(access_token.strip())
        self_hosted_url = credentials.get("self_hosted_vl_url")
        if not has_access_token and not self_hosted_url:
            raise ToolProviderCredentialValidationError(
                "An AI Studio access token or a Self-hosted PaddleOCR-VL URL must be provided"
            )

        # Get base_url (optional, uses SDK default if not provided)
        base_url = credentials.get("base_url")

        # Test with OCR (works for all models)
        test_file = (
            "https://paddle-model-ecology.bj.bcebos.com/paddlex/imgs/demo_image/general_ocr_002.png"
        )

        try:
            if self_hosted_url:
                check_self_hosted_service(*get_self_hosted_config(credentials))
            if not has_access_token:
                return
            client_config = get_api_client_config(
                access_token=access_token,
                base_url=base_url,
            )
            call_paddleocr_api(
                model=DEFAULT_OCR_MODEL,
                file_url=test_file,
                file_path=None,
                options={},
                client_config=client_config,
                is_document_parsing=False,
            )
        except Exception as e:
            raise ToolProviderCredentialValidationError(f"Validation failed: {e}") from e
