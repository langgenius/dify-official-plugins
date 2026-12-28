from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
import requests

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
if str(PLUGIN_ROOT) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT))

from dify_plugin.errors.model import InvokeError
from dify_plugin.errors.tool import ToolProviderCredentialValidationError
from provider.kie import KieProvider
from tools._client import (
    create_task,
    extract_result_urls,
    poll_task,
    redact_secret,
    validate_kie_credentials,
)
from tools.kie_image import KieImageTool
from tools.kie_music import KieMusicTool
from tools.kie_video import KieVideoTool


class _DummyResponse:
    def __init__(
        self,
        status_code: int = 200,
        json_data: dict[str, Any] | None = None,
        content: bytes = b"",
        headers: dict[str, str] | None = None,
    ) -> None:
        self.status_code = status_code
        self._json_data = json_data
        self.content = content
        self.headers = headers or {}

    @property
    def ok(self) -> bool:
        return 200 <= self.status_code < 300

    def json(self) -> dict[str, Any]:
        if self._json_data is None:
            raise ValueError("No JSON")
        return self._json_data

    def raise_for_status(self) -> None:
        if not self.ok:
            raise requests.HTTPError(f"HTTP {self.status_code}")


def _bind_tool(tool_cls: Any, credentials: dict[str, Any]) -> Any:
    tool = tool_cls.__new__(tool_cls)
    tool.runtime = SimpleNamespace(credentials=credentials)
    tool.create_json_message = lambda data: SimpleNamespace(type="json", message=data)
    tool.create_text_message = lambda text: SimpleNamespace(type="text", message=text)
    tool.create_blob_message = lambda blob, meta: SimpleNamespace(type="blob", blob=blob, meta=meta)
    return tool


def test_validate_credentials_success_and_rejection() -> None:
    session = MagicMock()
    session.get.return_value = _DummyResponse(200, {"code": 200, "data": 120.5})
    balance = validate_kie_credentials({"kie_api_key": "kie-secret-token"}, session=session)
    assert balance == pytest.approx(120.5)
    called_headers = session.get.call_args.kwargs["headers"]
    assert called_headers["Authorization"] == "Bearer kie-secret-token"

    provider = KieProvider.__new__(KieProvider)
    with pytest.raises(ToolProviderCredentialValidationError, match="required"):
        provider._validate_credentials({"kie_api_key": "  "})

    session_401 = MagicMock()
    session_401.get.return_value = _DummyResponse(401, {"code": 401, "msg": "Unauthorized"})
    with patch("tools._client.requests", session_401):
        with pytest.raises(ToolProviderCredentialValidationError, match="Invalid Kie AI API Key"):
            provider._validate_credentials({"kie_api_key": "bad-key"})


def test_extract_result_urls_supports_image_video_and_music_shapes() -> None:
    assert extract_result_urls({"resultJson": json.dumps({"resultUrls": ["https://cdn.kie.ai/img1.png"]})}) == [
        "https://cdn.kie.ai/img1.png"
    ]
    assert extract_result_urls(
        {"response": {"data": [{"audio_url": "https://cdn.kie.ai/song1.mp3"}, {"audio_url": "https://cdn.kie.ai/song2.mp3"}]}}
    ) == ["https://cdn.kie.ai/song1.mp3", "https://cdn.kie.ai/song2.mp3"]
    assert extract_result_urls({"response": {"video_url": "https://cdn.kie.ai/clip.mp4"}}) == [
        "https://cdn.kie.ai/clip.mp4"
    ]


def test_create_and_poll_task_redacts_secret_on_upstream_error() -> None:
    secret = "kie-top-secret-12345"
    assert "***" in redact_secret(f"Bearer {secret} failed", secret)

    session = MagicMock()
    session.post.return_value = _DummyResponse(200, {"code": 200, "data": {"taskId": "task_abc"}})
    task_id = create_task(
        {"kie_api_key": secret},
        model="z-image",
        task_input={"prompt": "mountain"},
        session=session,
    )
    assert task_id == "task_abc"

    session.get.side_effect = [
        _DummyResponse(200, {"code": 200, "data": {"state": "generating"}}),
        _DummyResponse(200, {"code": 200, "data": {"state": "fail", "failMsg": f"Rejected key {secret}"}}),
    ]
    with pytest.raises(RuntimeError) as exc_info:
        poll_task({"kie_api_key": secret}, task_id="task_abc", session=session, sleep_fn=lambda _: None)
    assert secret not in str(exc_info.value)
    assert "***" in str(exc_info.value)


def test_image_video_and_music_tools_invoke_end_to_end() -> None:
    creds = {"kie_api_key": "kie-unit-key"}

    # 1. Image tool
    img_tool = _bind_tool(KieImageTool, creds)
    with (
        patch("tools.kie_image.create_task", return_value="img_task_1") as mock_create,
        patch("tools.kie_image.poll_task", return_value={"urls": ["https://cdn.kie.ai/out.png"]}),
        patch("tools.kie_image.download_media", return_value=(b"PNGDATA", "image/png")),
    ):
        msgs = list(img_tool._invoke({"prompt": "A neon lighthouse", "model": "z-image", "aspect_ratio": "16:9"}))
    mock_create.assert_called_once()
    assert msgs[0].type == "json" and msgs[0].message["task_id"] == "img_task_1"
    assert msgs[1].type == "blob" and msgs[1].blob == b"PNGDATA"

    # 2. Video tool (async non-blocking mode + blocking mode)
    vid_tool = _bind_tool(KieVideoTool, creds)
    with patch("tools.kie_video.create_task", return_value="vid_task_async"):
        async_msgs = list(
            vid_tool._invoke(
                {
                    "prompt": "Ocean waves",
                    "wait_for_completion": False,
                    "callback_url": "https://example.com/hook",
                }
            )
        )
    assert async_msgs[0].message["state"] == "submitted"

    with (
        patch("tools.kie_video.create_task", return_value="vid_task_sync"),
        patch("tools.kie_video.poll_task", return_value={"urls": ["https://cdn.kie.ai/out.mp4"]}),
        patch("tools.kie_video.download_media", return_value=(b"MP4DATA", "video/mp4")),
    ):
        sync_msgs = list(vid_tool._invoke({"prompt": "Ocean waves", "wait_for_completion": True}))
    assert sync_msgs[1].type == "blob" and sync_msgs[1].meta["mime_type"] == "video/mp4"

    # 3. Music tool
    mus_tool = _bind_tool(KieMusicTool, creds)
    with (
        patch("tools.kie_music.create_task", return_value="mus_task_1") as mus_create,
        patch("tools.kie_music.poll_task", return_value={"urls": ["https://cdn.kie.ai/track.mp3"]}),
        patch("tools.kie_music.download_media", return_value=(b"MP3DATA", "audio/mpeg")),
    ):
        mus_msgs = list(
            mus_tool._invoke(
                {
                    "prompt": "Midnight synthwave coding session",
                    "model": "V5",
                    "instrumental": True,
                }
            )
        )
    assert mus_create.call_args.kwargs["model"] == "ai-music-api/generate"
    assert mus_create.call_args.kwargs["task_input"]["instrumental"] is True
    assert mus_msgs[1].type == "blob" and mus_msgs[1].meta["mime_type"] == "audio/mpeg"

    with pytest.raises(InvokeError, match="Prompt"):
        list(img_tool._invoke({"prompt": " "}))
