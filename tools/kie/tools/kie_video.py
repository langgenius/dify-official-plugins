from collections.abc import Generator
from typing import Any

from dify_plugin import Tool
from dify_plugin.entities.tool import ToolInvokeMessage
from dify_plugin.errors.model import InvokeError

from tools._client import create_task, download_media, poll_task


class KieVideoTool(Tool):
    """Dify tool for Kie AI asynchronous video generation."""

    def _invoke(self, tool_parameters: dict[str, Any]) -> Generator[ToolInvokeMessage, None, None]:
        prompt = str(tool_parameters.get("prompt") or "").strip()
        if not prompt:
            raise InvokeError("Prompt is required for Kie AI video generation.")

        model = (
            str(tool_parameters.get("custom_model") or "").strip()
            or str(tool_parameters.get("model") or "veo3_fast").strip()
        )
        aspect_ratio = str(tool_parameters.get("aspect_ratio") or "16:9").strip()
        image_url = str(tool_parameters.get("image_url") or "").strip()
        callback_url = str(tool_parameters.get("callback_url") or "").strip() or None
        wait_raw = tool_parameters.get("wait_for_completion", True)
        wait_for_completion = wait_raw is not False and str(wait_raw).lower() != "false"

        task_input: dict[str, Any] = {
            "prompt": prompt,
            "aspect_ratio": aspect_ratio,
        }
        if image_url:
            task_input["image_url"] = image_url
            task_input["imageUrls"] = [image_url]

        try:
            task_id = create_task(
                self.runtime.credentials,
                model=model,
                task_input=task_input,
                callback_url=callback_url,
            )
            if not wait_for_completion:
                yield self.create_json_message(
                    {
                        "task_id": task_id,
                        "model": model,
                        "state": "submitted",
                        "callback_url": callback_url,
                    }
                )
                yield self.create_text_message(f"Submitted Kie AI video task: {task_id}")
                return

            result = poll_task(self.runtime.credentials, task_id=task_id, max_wait_seconds=540.0)
            urls = result["urls"]
            if not urls:
                raise InvokeError(f"Kie AI video task {task_id} succeeded but returned no video URL.")
            blob, detected_mime = download_media(urls[0], timeout=120.0)
        except (ValueError, RuntimeError, TimeoutError, Exception) as exc:
            if isinstance(exc, InvokeError):
                raise
            raise InvokeError(str(exc)) from exc

        mime_type = detected_mime if detected_mime.startswith("video/") else "video/mp4"
        yield self.create_json_message({"task_id": task_id, "model": model, "urls": urls})
        yield self.create_blob_message(
            blob=blob,
            meta={"mime_type": mime_type, "filename": f"kie_video_{task_id}.mp4"},
        )
