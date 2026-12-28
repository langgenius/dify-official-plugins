from collections.abc import Generator
from typing import Any

from dify_plugin import Tool
from dify_plugin.entities.tool import ToolInvokeMessage
from dify_plugin.errors.model import InvokeError

from tools._client import create_task, download_media, poll_task


class KieMusicTool(Tool):
    """Dify tool for Kie AI music generation (ai-music-api/generate)."""

    def _invoke(self, tool_parameters: dict[str, Any]) -> Generator[ToolInvokeMessage, None, None]:
        prompt = str(tool_parameters.get("prompt") or "").strip()
        if not prompt:
            raise InvokeError("Prompt or lyrics are required for Kie AI music generation.")

        model_version = str(tool_parameters.get("model") or "V5").strip()
        inst_raw = tool_parameters.get("instrumental", False)
        instrumental = inst_raw is True or str(inst_raw).lower() == "true"
        custom_raw = tool_parameters.get("custom_mode", False)
        custom_mode = custom_raw is True or str(custom_raw).lower() == "true"
        style = str(tool_parameters.get("style") or "").strip()
        title = str(tool_parameters.get("title") or "").strip()

        task_input: dict[str, Any] = {
            "prompt": prompt,
            "model": model_version,
            "customMode": custom_mode,
            "instrumental": instrumental,
        }
        if custom_mode:
            if style:
                task_input["style"] = style
            if title:
                task_input["title"] = title

        try:
            task_id = create_task(
                self.runtime.credentials,
                model="ai-music-api/generate",
                task_input=task_input,
            )
            result = poll_task(self.runtime.credentials, task_id=task_id, max_wait_seconds=420.0)
            urls = result["urls"]
            if not urls:
                raise InvokeError(f"Kie AI music task {task_id} succeeded but returned no audio URL.")
            blob, detected_mime = download_media(urls[0], timeout=120.0)
        except (ValueError, RuntimeError, TimeoutError, Exception) as exc:
            if isinstance(exc, InvokeError):
                raise
            raise InvokeError(str(exc)) from exc

        mime_type = detected_mime if detected_mime.startswith("audio/") else "audio/mpeg"
        yield self.create_json_message({"task_id": task_id, "model": model_version, "urls": urls})
        yield self.create_blob_message(
            blob=blob,
            meta={"mime_type": mime_type, "filename": f"kie_music_{task_id}.mp3"},
        )
