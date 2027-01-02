from collections.abc import Generator
from typing import Any

from dify_plugin import Tool
from dify_plugin.entities.tool import ToolInvokeMessage
from dify_plugin.errors.model import InvokeError

from tools._client import create_task, download_media, poll_task


class KieImageTool(Tool):
    """Dify tool for Kie AI asynchronous image generation."""

    def _invoke(self, tool_parameters: dict[str, Any]) -> Generator[ToolInvokeMessage, None, None]:
        prompt = str(tool_parameters.get("prompt") or "").strip()
        if not prompt:
            raise InvokeError("Prompt is required for Kie AI image generation.")

        model = (
            str(tool_parameters.get("custom_model") or "").strip()
            or str(tool_parameters.get("model") or "z-image").strip()
        )
        aspect_ratio = str(tool_parameters.get("aspect_ratio") or "1:1").strip()
        image_url = str(tool_parameters.get("image_url") or "").strip()

        task_input: dict[str, Any] = {
            "prompt": prompt,
            "aspect_ratio": aspect_ratio,
        }
        if image_url:
            task_input["image_urls"] = [image_url]

        try:
            task_id = create_task(self.runtime.credentials, model=model, task_input=task_input)
            result = poll_task(self.runtime.credentials, task_id=task_id, max_wait_seconds=240.0)
            urls = result["urls"]
            if not urls:
                raise InvokeError(f"Kie AI image task {task_id} succeeded but returned no image URL.")
            blob, detected_mime = download_media(urls[0])
        except (ValueError, RuntimeError, TimeoutError, Exception) as exc:
            if isinstance(exc, InvokeError):
                raise
            raise InvokeError(str(exc)) from exc

        mime_type = detected_mime if detected_mime.startswith("image/") else "image/png"
        ext = "jpg" if "jpeg" in mime_type or "jpg" in mime_type else ("webp" if "webp" in mime_type else "png")

        yield self.create_json_message({"task_id": task_id, "model": model, "urls": urls})
        yield self.create_blob_message(
            blob=blob,
            meta={"mime_type": mime_type, "filename": f"kie_image_{task_id}.{ext}"},
        )
