from collections.abc import Generator
from typing import Any

from dify_plugin import Tool
from dify_plugin.entities.tool import ToolInvokeMessage
from dify_plugin.errors.model import InvokeError

from tools._client import encode_file_base64, submit_and_poll


class KlingAIVideoTool(Tool):
    """Dify tool for Kling AI Text-to-Video and Image-to-Video generation."""

    def _invoke(self, tool_parameters: dict[str, Any]) -> Generator[ToolInvokeMessage, None, None]:
        prompt = str(tool_parameters.get("prompt") or "").strip()
        image = tool_parameters.get("image")
        last_frame = tool_parameters.get("last_frame")
        if last_frame and not image:
            raise InvokeError("Start Frame Image is required when End Frame Image is provided.")
        if not image and not prompt:
            raise InvokeError("Prompt is required for Text-to-Video generation.")

        body: dict[str, Any] = {
            "model_name": str(tool_parameters.get("model") or "kling-v2-6"),
            "mode": str(tool_parameters.get("mode") or "std"),
            "duration": str(tool_parameters.get("duration") or "5"),
        }
        if prompt:
            body["prompt"] = prompt
        if tool_parameters.get("negative_prompt"):
            body["negative_prompt"] = str(tool_parameters["negative_prompt"]).strip()

        if image:
            endpoint = "videos/image2video"
            body["image"] = encode_file_base64(image)
            if last_frame:
                body["image_tail"] = encode_file_base64(last_frame)
        else:
            endpoint = "videos/text2video"
            if tool_parameters.get("aspect_ratio"):
                body["aspect_ratio"] = str(tool_parameters["aspect_ratio"])

        video_bytes, _url = submit_and_poll(self.runtime.credentials, endpoint, body, result_key="videos")
        yield self.create_blob_message(
            blob=video_bytes,
            meta={"mime_type": "video/mp4", "filename": "kling_output.mp4"},
        )
