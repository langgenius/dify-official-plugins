import base64
import pathlib
import sys
import types
from unittest.mock import Mock

import pytest
import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# Minimal dify_plugin stubs when testing standalone without dify_plugin daemon installed.
if "dify_plugin" not in sys.modules:
    dify_mod = types.ModuleType("dify_plugin")
    err_mod = types.ModuleType("dify_plugin.errors")
    tool_err_mod = types.ModuleType("dify_plugin.errors.tool")
    model_err_mod = types.ModuleType("dify_plugin.errors.model")
    ent_mod = types.ModuleType("dify_plugin.entities")
    tool_ent_mod = types.ModuleType("dify_plugin.entities.tool")

    class InvokeError(Exception):
        pass

    class ToolProviderCredentialValidationError(Exception):
        pass

    class ToolProvider:
        pass

    class Tool:
        def __init__(self, runtime):
            self.runtime = runtime

        def create_blob_message(self, blob: bytes, meta: dict):
            return {"type": "blob", "blob": blob, "meta": meta}

    class ToolInvokeMessage(dict):
        pass

    dify_mod.Tool = Tool
    dify_mod.ToolProvider = ToolProvider
    dify_mod.Plugin = Mock
    dify_mod.DifyPluginEnv = Mock
    tool_err_mod.ToolProviderCredentialValidationError = ToolProviderCredentialValidationError
    model_err_mod.InvokeError = InvokeError
    tool_ent_mod.ToolInvokeMessage = ToolInvokeMessage

    sys.modules["dify_plugin"] = dify_mod
    sys.modules["dify_plugin.errors"] = err_mod
    sys.modules["dify_plugin.errors.tool"] = tool_err_mod
    sys.modules["dify_plugin.errors.model"] = model_err_mod
    sys.modules["dify_plugin.entities"] = ent_mod
    sys.modules["dify_plugin.entities.tool"] = tool_ent_mod

from dify_plugin.errors.model import InvokeError
from dify_plugin.errors.tool import ToolProviderCredentialValidationError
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


def test_yaml_manifests_and_icons_valid():
    for rel in ("manifest.yaml", "provider/klingai.yaml", "tools/klingai_video.yaml", "tools/klingai_image.yaml"):
        data = yaml.safe_load((ROOT / rel).read_text())
        assert isinstance(data, dict), rel
    for icon in ("_assets/icon.svg", "_assets/icon-dark.svg"):
        svg = (ROOT / icon).read_text()
        assert "<svg" in svg and "M20 20 V80" not in svg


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

    runtime = types.SimpleNamespace(credentials={"kling_domain": "com", "kling_api_key": "secret-kling"})
    tool = KlingAIVideoTool(runtime)
    msgs = list(tool._invoke({"model": "kling-v2-6", "prompt": "cinematic neon rain", "mode": "pro", "duration": "5", "aspect_ratio": "16:9"}))
    assert calls[0][1] == "https://api-beijing.klingai.com/v1/videos/text2video"
    assert calls[0][2]["Authorization"] == "Bearer secret-kling"
    assert msgs == [{"type": "blob", "blob": b"mp4bytes", "meta": {"mime_type": "video/mp4", "filename": "kling_output.mp4"}}]

    calls.clear()
    kf1 = types.SimpleNamespace(blob=b"png1")
    kf2 = types.SimpleNamespace(blob=b"png2")
    runtime_ai = types.SimpleNamespace(credentials={"kling_domain": "ai", "kling_api_key": "secret-kling"})
    tool_ai = KlingAIVideoTool(runtime_ai)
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

    runtime = types.SimpleNamespace(credentials={"kling_domain": "ai", "kling_api_key": "secret-kling"})
    tool = KlingAIImageTool(runtime)
    ref = types.SimpleNamespace(blob=b"refbytes")
    out = list(tool._invoke({"model": "kling-v2-1", "prompt": "studio product shot", "image": ref, "aspect_ratio": "1:1"}))
    assert calls[0][1] == "https://api-singapore.klingai.com/v1/images/generations"
    assert calls[0][2]["image"] == base64.b64encode(b"refbytes").decode("ascii")
    assert out[0]["meta"]["mime_type"] == "image/png"

    monkeypatch.setattr(_client.requests, "request", lambda *a, **kw: _Resp(401, {"message": "invalid"}))
    with pytest.raises(InvokeError) as exc:
        list(tool._invoke({"prompt": "test"}))
    assert "secret-kling" not in str(exc.value)
