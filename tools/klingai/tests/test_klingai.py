import base64
import pathlib
import sys
import types
from hashlib import sha256
from xml.etree import ElementTree

import pytest
from dify_plugin import DifyPluginEnv
from dify_plugin.core.plugin_registration import PluginRegistration
from dify_plugin.errors.model import InvokeError
from dify_plugin.errors.tool import ToolProviderCredentialValidationError

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from provider.klingai import KlingAIProvider
from tools import _client
from tools.klingai_image import KlingAIImageTool
from tools.klingai_video import KlingAIVideoTool


class _Resp:
    def __init__(self, status_code=200, payload=None, content=b""):
        self.status_code = status_code
        self.ok = 200 <= status_code < 300
        self._payload = payload
        self.content = content

    def json(self):
        return self._payload

    def raise_for_status(self):
        if not self.ok:
            raise RuntimeError(f"HTTP {self.status_code}")


def test_plugin_registration_and_icons(monkeypatch):
    monkeypatch.chdir(ROOT)
    plugin = PluginRegistration(DifyPluginEnv())
    provider, _, tools = plugin.tools_mapping["klingai"]
    assert set(tools) == {"klingai_video", "klingai_image"}
    assets = {asset.filename: asset.data for asset in plugin.files}
    for key in ("icon", "icon_dark"):
        filename = getattr(plugin.configuration, key)
        assert getattr(provider.identity, key) == filename
        image = ElementTree.fromstring(assets[filename]).find("{http://www.w3.org/2000/svg}image")
        href = image.attrib["{http://www.w3.org/1999/xlink}href"]
        png = base64.b64decode(href.removeprefix("data:image/png;base64,"), validate=True)
        # Both themes use the approved Kling AI logo.
        assert sha256(png).hexdigest() == "6cb6f7857be8c718a6d6768da67389e169abdacbe5402933378a19a812da9995"


def test_provider_credential_validation():
    provider = KlingAIProvider()
    provider._validate_credentials({"kling_domain": "ai", "kling_api_key": "k-secret"})
    with pytest.raises(ToolProviderCredentialValidationError):
        provider._validate_credentials({"kling_domain": "ai", "kling_api_key": "   "})


def test_video_text2video_and_image2video(monkeypatch):
    calls = []
    monkeypatch.setattr(_client.time, "sleep", lambda *_: None)

    def fake_request(method, url, headers=None, json=None, timeout=60):
        calls.append((method, url, headers, json))
        if method == "POST":
            return _Resp(200, {"code": 0, "data": {"task_id": "v_task_1"}})
        n = sum(1 for c in calls if c[0] == "GET")
        if n == 1:
            return _Resp(200, {"code": 0, "data": {"task_status": "processing"}})
        return _Resp(200, {"code": 0, "data": {"task_status": "succeed", "task_result": {"videos": [{"url": "https://cdn.klingai.com/v.mp4"}]}}})

    monkeypatch.setattr(_client.requests, "request", fake_request)
    monkeypatch.setattr(_client.requests, "get", lambda url, timeout=180: _Resp(200, content=b"mp4bytes"))

    tool = KlingAIVideoTool.from_credentials({"kling_domain": "com", "kling_api_key": "secret-kling"})
    msgs = list(tool._invoke({"model": "kling-v2-6", "prompt": "cinematic neon rain", "mode": "pro", "duration": "5", "aspect_ratio": "16:9"}))
    assert calls[0][1] == "https://api-beijing.klingai.com/v1/videos/text2video"
    assert calls[0][2]["Authorization"] == "Bearer secret-kling"
    assert len(msgs) == 1
    assert msgs[0].message.blob == b"mp4bytes"
    assert msgs[0].meta == {"mime_type": "video/mp4", "filename": "kling_output.mp4"}

    calls.clear()
    kf1 = types.SimpleNamespace(blob=b"png1")
    kf2 = types.SimpleNamespace(blob=b"png2")
    tool_ai = KlingAIVideoTool.from_credentials({"kling_domain": "ai", "kling_api_key": "secret-kling"})
    list(tool_ai._invoke({"model": "kling-v2-1", "prompt": "dolly in", "image": kf1, "last_frame": kf2}))
    assert calls[0][1] == "https://api-singapore.klingai.com/v1/videos/image2video"
    assert calls[0][3]["image"] == base64.b64encode(b"png1").decode("ascii")
    assert calls[0][3]["image_tail"] == base64.b64encode(b"png2").decode("ascii")


def test_image_generation_and_secret_redaction(monkeypatch):
    calls = []
    monkeypatch.setattr(_client.time, "sleep", lambda *_: None)

    def fake_request(method, url, headers=None, json=None, timeout=60):
        calls.append((method, url, json))
        if method == "POST":
            return _Resp(200, {"code": 0, "data": {"task_id": "img_1"}})
        return _Resp(200, {"code": 0, "data": {"task_status": "succeed", "task_result": {"images": [{"url": "https://cdn.klingai.com/img.png"}]}}})

    monkeypatch.setattr(_client.requests, "request", fake_request)
    monkeypatch.setattr(_client.requests, "get", lambda url, timeout=180: _Resp(200, content=b"pngbytes"))

    tool = KlingAIImageTool.from_credentials({"kling_domain": "ai", "kling_api_key": "secret-kling"})
    ref = types.SimpleNamespace(blob=b"refbytes")
    out = list(tool._invoke({"model": "kling-v2-1", "prompt": "studio product shot", "image": ref, "aspect_ratio": "1:1"}))
    assert calls[0][1] == "https://api-singapore.klingai.com/v1/images/generations"
    assert calls[0][2]["image"] == base64.b64encode(b"refbytes").decode("ascii")
    assert out[0].message.blob == b"pngbytes"
    assert out[0].meta["mime_type"] == "image/png"

    monkeypatch.setattr(_client.requests, "request", lambda *a, **kw: _Resp(401, {"message": "invalid"}))
    with pytest.raises(InvokeError) as exc:
        list(tool._invoke({"prompt": "test"}))
    assert "secret-kling" not in str(exc.value)
