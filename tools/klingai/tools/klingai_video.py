from collections.abc import Generator
from typing import Any

from dify_plugin import Tool
from dify_plugin.entities.tool import ToolInvokeMessage
from dify_plugin.errors.model import InvokeError

from tools._client import submit_video_and_poll
from tools.user_auth import SignInRequired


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

        try:
            video_bytes, _url = submit_video_and_poll(
                self.runtime.credentials,
                prompt=prompt,
                model=str(tool_parameters.get("model") or "").strip() or None,
                image=image,
                last_frame=last_frame,
                negative_prompt=str(tool_parameters.get("negative_prompt") or "").strip() or None,
                mode=str(tool_parameters.get("mode") or "std"),
                duration=str(tool_parameters.get("duration") or "5"),
                aspect_ratio=str(tool_parameters.get("aspect_ratio") or "").strip() or None,
                tool=self,
            )
        except SignInRequired as exc:
            yield self.create_text_message(str(exc))
            return

        yield self.create_blob_message(
            blob=video_bytes,
            meta={"mime_type": "video/mp4", "filename": "kling_output.mp4"},
        )
