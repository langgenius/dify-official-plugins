from collections.abc import Generator
from typing import Any

from dify_plugin import Tool
from dify_plugin.entities.tool import ToolInvokeMessage
from dify_plugin.errors.model import InvokeError

from tools._client import encode_file_base64, submit_and_poll


class KlingAIImageTool(Tool):
    """Dify tool for Kling AI Image Generation and reference-guided creation."""

    def _invoke(self, tool_parameters: dict[str, Any]) -> Generator[ToolInvokeMessage, None, None]:
        prompt = str(tool_parameters.get("prompt") or "").strip()
        if not prompt:
            raise InvokeError("Prompt is required for image generation.")

        body: dict[str, Any] = {
            "model_name": str(tool_parameters.get("model") or "kling-v2-1"),
            "prompt": prompt,
            "n": 1,
        }
        if tool_parameters.get("image"):
            body["image"] = encode_file_base64(tool_parameters["image"])
        if tool_parameters.get("aspect_ratio"):
            body["aspect_ratio"] = str(tool_parameters["aspect_ratio"])

        image_bytes, _url = submit_and_poll(
            self.runtime.credentials, "images/generations", body, result_key="images"
        )
        yield self.create_blob_message(
            blob=image_bytes,
            meta={"mime_type": "image/png", "filename": "kling_output.png"},
        )
