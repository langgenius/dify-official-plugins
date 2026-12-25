from collections.abc import Generator
from typing import Any

from dify_plugin import Tool
from dify_plugin.entities.tool import ToolInvokeMessage
from dify_plugin.errors.model import InvokeError

from tools._client import submit_image_and_poll
from tools.user_auth import SignInRequired


class KlingAIImageTool(Tool):
    """Dify tool for Kling AI Image Generation and reference-guided creation."""

    def _invoke(self, tool_parameters: dict[str, Any]) -> Generator[ToolInvokeMessage, None, None]:
        prompt = str(tool_parameters.get("prompt") or "").strip()
        if not prompt:
            raise InvokeError("Prompt is required for image generation.")

        try:
            image_bytes, _url = submit_image_and_poll(
                self.runtime.credentials,
                prompt=prompt,
                model=str(tool_parameters.get("model") or "").strip() or None,
                image=tool_parameters.get("image"),
                aspect_ratio=str(tool_parameters.get("aspect_ratio") or "").strip() or None,
                tool=self,
            )
        except SignInRequired as exc:
            yield self.create_text_message(str(exc))
            return

        yield self.create_blob_message(
            blob=image_bytes,
            meta={"mime_type": "image/png", "filename": "kling_output.png"},
        )
