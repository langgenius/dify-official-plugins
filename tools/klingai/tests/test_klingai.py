import base64
import hashlib
import json
import pathlib
import sys
import time
import types
import urllib.parse
from hashlib import sha256
from xml.etree import ElementTree

import pytest
from dify_plugin import DifyPluginEnv
from dify_plugin.core.plugin_registration import PluginRegistration
from dify_plugin.errors.model import InvokeError
from dify_plugin.errors.tool import ToolProviderCredentialValidationError
from werkzeug.test import EnvironBuilder
from werkzeug.wrappers import Request

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from endpoints.signin_callback import SignInCallbackEndpoint
from provider.klingai import KlingAIProvider
from tools import _client, user_auth
from tools.klingai_image import KlingAIImageTool
from tools.klingai_sign_out import KlingAISignOutTool
from tools.klingai_video import KlingAIVideoTool


class _Storage:
    def __init__(self):
        self.data: dict[str, bytes] = {}

    def set(self, key: str, value: bytes) -> None:
        self.data[key] = value

    def get(self, key: str) -> bytes:
        return self.data[key]

    def exist(self, key: str) -> bool:
        return key in self.data

    def delete(self, key: str) -> None:
        self.data.pop(key, None)


class _Resp:
    def __init__(self, status_code=200, payload=None, content=b"", headers=None, text=None):
        self.status_code = status_code
        self.ok = 200 <= status_code < 300
        self._payload = payload
        self.headers = headers or {}
        if text is not None:
            self.text = text
            self.content = text.encode("utf-8")
        elif content:
            self.content = content
            self.text = content.decode("utf-8", errors="replace")
        elif payload is not None:
            self.text = json.dumps(payload)
            self.content = self.text.encode("utf-8")
        else:
            self.content = b""
            self.text = ""

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload

    def raise_for_status(self):
        if not self.ok:
            raise RuntimeError(f"HTTP {self.status_code}")


def _attach_session(tool, storage=None, user_id="user-1"):
    tool.runtime = types.SimpleNamespace(credentials=tool.runtime.credentials, user_id=user_id)
    tool.session = types.SimpleNamespace(storage=storage or _Storage())
    return tool


def test_plugin_registration_and_icons(monkeypatch):
    monkeypatch.chdir(ROOT)
    plugin = PluginRegistration(DifyPluginEnv())
    provider, _, tools = plugin.tools_mapping["klingai"]
    assert set(tools) == {"klingai_video", "klingai_image", "klingai_sign_out"}
    assert plugin.endpoints_configuration
    assert any(rule.rule == "/klingai/callback" for rule in plugin.endpoints.iter_rules())
    assets = {asset.filename: asset.data for asset in plugin.files}
    for key in ("icon", "icon_dark"):
        filename = getattr(plugin.configuration, key)
        assert getattr(provider.identity, key) == filename
        image = ElementTree.fromstring(assets[filename]).find("{http://www.w3.org/2000/svg}image")
        href = image.attrib["{http://www.w3.org/1999/xlink}href"]
        png = base64.b64decode(href.removeprefix("data:image/png;base64,"), validate=True)
        assert sha256(png).hexdigest() == "6cb6f7857be8c718a6d6768da67389e169abdacbe5402933378a19a812da9995"


def test_provider_credential_validation():
    provider = KlingAIProvider()
    provider._validate_credentials({"kling_domain": "ai", "kling_api_key": "k-secret"})
    with pytest.raises(ToolProviderCredentialValidationError):
        provider._validate_credentials({"kling_domain": "ai", "kling_api_key": "   "})

    # OAuth 2.1 + PKCE per-user mode (DCR allows blank client_id)
    provider._validate_credentials(
        {
            "auth_mode": "per_user",
            "kling_domain": "com",
            "oauth_redirect_uri": "https://dify.example.com/e/abc/klingai/callback",
        }
    )
    with pytest.raises(ToolProviderCredentialValidationError):
        provider._validate_credentials({"auth_mode": "per_user", "kling_domain": "ai", "oauth_redirect_uri": ""})
    with pytest.raises(ToolProviderCredentialValidationError):
        provider._validate_credentials(
            {"auth_mode": "per_user", "kling_domain": "ai", "oauth_redirect_uri": "http://evil.example.com/cb"}
        )

    # Static OAuth bearer token mode
    provider._validate_credentials({"auth_mode": "oauth_token", "kling_domain": "ai", "oauth_access_token": "tok-1"})
    with pytest.raises(ToolProviderCredentialValidationError):
        provider._validate_credentials({"auth_mode": "oauth_token", "kling_domain": "ai", "oauth_access_token": ""})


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


def _call_callback(storage, query):
    request = Request(EnvironBuilder(path="/klingai/callback", query_string=query).get_environ())
    return SignInCallbackEndpoint(types.SimpleNamespace(storage=storage))._invoke(request, {}, {})


def test_per_user_oauth_pkce_dcr_and_mcp_video(monkeypatch):
    monkeypatch.setattr(_client.time, "sleep", lambda *_: None)
    storage = _Storage()
    redirect_uri = "https://dify.example.com/e/hook-1/klingai/callback"
    creds = {
        "auth_mode": "per_user",
        "kling_domain": "ai",
        "oauth_redirect_uri": redirect_uri,
    }

    http_calls = []

    def fake_post(url, headers=None, json=None, data=None, files=None, timeout=60):
        http_calls.append({"url": url, "headers": headers or {}, "json": json, "data": data, "files": files})
        if url == "https://kling.ai/auth/register":
            assert json["client_name"] == "Dify"
            assert json["token_endpoint_auth_method"] == "none"
            assert json["redirect_uris"] == [redirect_uri]
            return _Resp(201, {"client_id": "dcr_client_1"})

        if url == "https://kling.ai/auth/token":
            if data["grant_type"] == "authorization_code":
                assert data["client_id"] == "dcr_client_1"
                assert data["resource"] == "https://kling.ai/mcp/plugin"
                assert data["redirect_uri"] == redirect_uri
                assert data["code"] == "auth-code-123"
                assert len(data["code_verifier"]) >= 43
                return _Resp(
                    200,
                    {
                        "access_token": "oauth-access-1",
                        "refresh_token": "oauth-refresh-1",
                        "expires_in": 3600,
                    },
                )
            if data["grant_type"] == "refresh_token":
                assert data["refresh_token"] == "oauth-refresh-1"
                assert data["resource"] == "https://kling.ai/mcp/plugin"
                return _Resp(
                    200,
                    {
                        "access_token": "oauth-access-2",
                        "refresh_token": "oauth-refresh-2",
                        "expires_in": 3600,
                    },
                )

        if url == "https://kling.ai/mcp/plugin":
            method = json["method"]
            if method == "initialize":
                return _Resp(200, {"jsonrpc": "2.0", "id": json["id"], "result": {"protocolVersion": "2025-03-26"}}, headers={"Mcp-Session-Id": "mcp-sess-9"})
            if method == "notifications/initialized":
                return _Resp(202)
            assert headers.get("Mcp-Session-Id") == "mcp-sess-9"
            tool_name = json["params"]["name"]
            args = json["params"]["arguments"]
            if tool_name == "who_am_i":
                return _Resp(
                    200,
                    {
                        "jsonrpc": "2.0",
                        "id": json["id"],
                        "result": {
                            "structuredContent": {
                                "availableModels": {
                                    "text_to_video": {
                                        "defaultModel": "kling-video-v4_5_preview",
                                        "models": [
                                            {
                                                "model": "kling-video-v4_5_preview",
                                                "arguments": [
                                                    {"name": "prompt"},
                                                    {"name": "mode"},
                                                    {"name": "duration"},
                                                    {"name": "aspectRatio"},
                                                ],
                                                "inputs": [],
                                            }
                                        ],
                                    }
                                }
                            }
                        },
                    },
                )
            if tool_name == "text_to_video":
                assert args["model"] == "kling-video-v4_5_preview"
                arg_map = {item["name"]: item["value"] for item in args["arguments"]}
                assert arg_map["prompt"] == "golden hour drone sweep"
                assert arg_map["aspectRatio"] == "16:9"
                # Exercise Streamable HTTP text/event-stream decoding too.
                sse = "event: message\ndata: " + __import__("json").dumps(
                    {"jsonrpc": "2.0", "id": json["id"], "result": {"content": [{"type": "text", "text": __import__("json").dumps({"generationId": "gen-v45-1"})}]}}
                ) + "\n\n"
                return _Resp(200, headers={"Content-Type": "text/event-stream"}, text=sse)
            if tool_name == "query_tasks":
                return _Resp(
                    200,
                    {
                        "jsonrpc": "2.0",
                        "id": json["id"],
                        "result": {
                            "structuredContent": {
                                "generationId": "gen-v45-1",
                                "status": "COMPLETED",
                                "works": [{"url": "https://cdn.kling.ai/out.mp4"}],
                            }
                        },
                    },
                )
        raise AssertionError(f"Unexpected POST {url}")

    monkeypatch.setattr(user_auth.requests, "post", fake_post)
    monkeypatch.setattr(_client.requests, "post", fake_post)
    monkeypatch.setattr(_client.requests, "get", lambda url, timeout=180: _Resp(200, content=b"v45mp4"))

    video_tool = _attach_session(KlingAIVideoTool.from_credentials(creds), storage=storage, user_id="u-1")

    # 1. First invocation returns short sign-in link
    first_msgs = list(video_tool._invoke({"model": "kling-v2-6", "prompt": "golden hour drone sweep", "aspect_ratio": "16:9"}))
    assert len(first_msgs) == 1
    first_text = first_msgs[0].message.text
    short_link = first_text.rsplit("\n", 1)[-1]
    assert short_link.startswith(f"{redirect_uri}?start=")
    start_token = urllib.parse.parse_qs(urllib.parse.urlparse(short_link).query)["start"][0]

    # 2. Visiting short link redirects to Kling AI with S256 PKCE & RFC 8707 resource
    redirect_resp = _call_callback(storage, {"start": start_token})
    assert redirect_resp.status_code == 302
    auth_url = redirect_resp.headers["Location"]
    parsed_auth = urllib.parse.urlparse(auth_url)
    assert f"{parsed_auth.scheme}://{parsed_auth.netloc}{parsed_auth.path}" == "https://kling.ai/auth/authorize"
    q = urllib.parse.parse_qs(parsed_auth.query)
    assert q["client_id"] == ["dcr_client_1"]
    assert q["code_challenge_method"] == ["S256"]
    assert q["resource"] == ["https://kling.ai/mcp/plugin"]
    assert q["redirect_uri"] == [redirect_uri]

    # 3. Calling tool before browser callback completes re-prompts cleanly
    pending_msgs = list(video_tool._invoke({"prompt": "golden hour drone sweep"}))
    assert short_link in pending_msgs[0].message.text

    # 4. OAuth callback receives authorization code
    cb_resp = _call_callback(storage, {"state": q["state"][0], "code": "auth-code-123"})
    assert cb_resp.status_code == 200
    assert b"Signed in to Kling AI" in cb_resp.data

    # 5. Next invocation exchanges code + verifies S256 challenge matches verifier + runs MCP generation
    out_msgs = list(video_tool._invoke({"model": "kling-v2-6", "prompt": "golden hour drone sweep", "aspect_ratio": "16:9"}))
    assert out_msgs[0].message.blob == b"v45mp4"
    token_call = next(c for c in http_calls if c["url"] == "https://kling.ai/auth/token")
    expected_challenge = base64.urlsafe_b64encode(
        hashlib.sha256(token_call["data"]["code_verifier"].encode()).digest()
    ).rstrip(b"=").decode()
    assert q["code_challenge"] == [expected_challenge]

    # 6. Near-expiry token triggers silent refresh with resource indicator
    sign_in = user_auth.UserSignIn(creds, "u-1", storage)
    stored = sign_in.store.load("token")
    stored["expires_at"] = time.time() + 10
    sign_in.store.save("token", stored)
    assert sign_in.access_token() == "oauth-access-2"

    # 7. Sign-out removes stored user session
    sign_out_tool = _attach_session(KlingAISignOutTool.from_credentials(creds), storage=storage, user_id="u-1")
    so_msgs = list(sign_out_tool._invoke({}))
    assert "Signed out" in so_msgs[0].message.text
    assert sign_in.store.load("token") is None


def test_mcp_cn_image_upload_and_secret_redaction(monkeypatch):
    monkeypatch.setattr(_client.time, "sleep", lambda *_: None)
    storage = _Storage()
    creds = {
        "auth_mode": "oauth_token",
        "kling_domain": "com",
        "oauth_access_token": "super-secret-oauth-token",
    }

    def fake_post(url, headers=None, json=None, data=None, files=None, timeout=60):
        if url == "https://upload.klingai.com/direct":
            assert data == {"ticket": "tkt-1"}
            return _Resp(200, {"data": {"resourceUrl": "https://cdn.klingai.com/uploaded.png"}})

        assert url == "https://klingai.com/mcp/plugin"
        if json["method"] == "initialize":
            return _Resp(200, {"jsonrpc": "2.0", "id": json["id"], "result": {}})
        if json["method"] == "notifications/initialized":
            return _Resp(202)
        tname = json["params"]["name"]
        if tname == "who_am_i":
            return _Resp(
                200,
                {
                    "jsonrpc": "2.0",
                    "id": json["id"],
                    "result": {
                        "structuredContent": {
                            "availableModels": {
                                "image_to_image": {
                                    "defaultModel": "kling-image-v3_0",
                                    "models": [
                                        {
                                            "model": "kling-image-v3_0",
                                            "arguments": [{"name": "prompt"}, {"name": "aspectRatio"}],
                                            "inputs": [{"name": "image_1"}],
                                        }
                                    ],
                                }
                            }
                        }
                    },
                },
            )
        if tname == "file_upload":
            return _Resp(200, {"jsonrpc": "2.0", "id": json["id"], "result": {"structuredContent": {"ticket": "tkt-1", "uploadUrl": "https://upload.klingai.com/direct"}}})
        if tname == "image_to_image":
            inputs = json["params"]["arguments"]["inputs"]
            assert inputs == [{"name": "image_1", "inputType": "URL", "url": "https://cdn.klingai.com/uploaded.png"}]
            return _Resp(200, {"jsonrpc": "2.0", "id": json["id"], "result": {"structuredContent": {"generationId": "img-cn-1"}}})
        if tname == "query_tasks":
            return _Resp(200, {"jsonrpc": "2.0", "id": json["id"], "result": {"structuredContent": {"status": "SUCCEEDED", "works": [{"urlWithoutWatermark": "https://cdn.klingai.com/out.png"}]}}})
        raise AssertionError(f"Unexpected MCP call {tname}")

    monkeypatch.setattr(_client.requests, "post", fake_post)
    monkeypatch.setattr(_client.requests, "get", lambda url, timeout=180: _Resp(200, content=b"cnpng"))

    img_tool = _attach_session(KlingAIImageTool.from_credentials(creds), storage=storage)
    ref = types.SimpleNamespace(blob=b"\x89PNG\r\n\x1a\npayload", filename="ref.png")
    out = list(img_tool._invoke({"model": "auto", "prompt": "minimalist studio render", "image": ref, "aspect_ratio": "3:4"}))
    assert out[0].message.blob == b"cnpng"

    # Error responses must never expose the OAuth access token
    monkeypatch.setattr(
        _client.requests,
        "post",
        lambda *a, **kw: _Resp(500, text="token super-secret-oauth-token rejected"),
    )
    with pytest.raises(InvokeError) as exc:
        list(img_tool._invoke({"prompt": "test"}))
    assert "super-secret-oauth-token" not in str(exc.value)


def test_mcp_image_to_video_keyframes_401_refresh_and_callback_errors(monkeypatch):
    monkeypatch.setattr(_client.time, "sleep", lambda *_: None)
    storage = _Storage()
    redirect_uri = "https://dify.example.com/e/hook-2/klingai/callback"
    creds = {
        "auth_mode": "per_user",
        "kling_domain": "ai",
        "oauth_client_id": "static-client-1",
        "oauth_redirect_uri": redirect_uri,
    }
    # Invalid / unknown state & start tokens are rejected cleanly
    assert _call_callback(storage, {"state": "unknown_state_value_123456", "code": "x"}).status_code == 400
    assert _call_callback(storage, {"start": "badstart1234"}).status_code == 400

    # Pre-seed an access token that triggers 401 on first MCP call, then refreshes cleanly
    sign_in = user_auth.UserSignIn(creds, "u-kf", storage)
    sign_in.store.save(
        "token",
        {
            "access_token": "stale-token",
            "refresh_token": "rt-1",
            "expires_at": time.time() + 3600,
            "client_id": "static-client-1",
        },
    )

    uploads = []

    def fake_post(url, headers=None, json=None, data=None, files=None, timeout=60):
        if url == "https://kling.ai/auth/token":
            assert data["grant_type"] == "refresh_token"
            assert data["client_id"] == "static-client-1"
            return _Resp(200, {"access_token": "fresh-token", "refresh_token": "rt-2", "expires_in": 3600})
        if url == "https://upload.kling.ai/up":
            uploads.append(files["file"][0])
            return _Resp(200, {"url": f"https://cdn.kling.ai/{files['file'][0]}"})
        assert url == "https://kling.ai/mcp/plugin"
        if headers.get("Authorization") == "Bearer stale-token":
            return _Resp(401, {"error": "invalid_token"})
        assert headers.get("Authorization") == "Bearer fresh-token"
        if json["method"] == "initialize":
            return _Resp(200, {"jsonrpc": "2.0", "id": json["id"], "result": {}})
        if json["method"] == "notifications/initialized":
            return _Resp(202)
        tname = json["params"]["name"]
        if tname == "who_am_i":
            return _Resp(
                200,
                {
                    "jsonrpc": "2.0",
                    "id": json["id"],
                    "result": {
                        "structuredContent": {
                            "availableModels": {
                                "image_to_video": {
                                    "defaultModel": "kling-video-v4_0",
                                    "models": [
                                        {
                                            "model": "kling-video-v4_0",
                                            "arguments": [{"name": "prompt"}, {"name": "mode"}, {"name": "duration"}],
                                            "inputs": [{"name": "first_image"}, {"name": "tail_image"}],
                                        }
                                    ],
                                }
                            }
                        }
                    },
                },
            )
        if tname == "file_upload":
            return _Resp(200, {"jsonrpc": "2.0", "id": json["id"], "result": {"structuredContent": {"ticket": "tk", "uploadUrl": "https://upload.kling.ai/up"}}})
        if tname == "image_to_video":
            inputs = json["params"]["arguments"]["inputs"]
            assert inputs == [
                {"name": "first_image", "inputType": "URL", "url": "https://cdn.kling.ai/image.png"},
                {"name": "tail_image", "inputType": "URL", "url": "https://cdn.kling.ai/tail_image.png"},
            ]
            return _Resp(200, {"jsonrpc": "2.0", "id": json["id"], "result": {"structuredContent": {"generationId": "i2v-1"}}})
        if tname == "query_tasks":
            return _Resp(200, {"jsonrpc": "2.0", "id": json["id"], "result": {"structuredContent": {"status": "succeed", "works": [{"url": "https://cdn.kling.ai/kf.mp4"}]}}})
        raise AssertionError(f"Unexpected call {tname}")

    monkeypatch.setattr(user_auth.requests, "post", fake_post)
    monkeypatch.setattr(_client.requests, "post", fake_post)
    monkeypatch.setattr(_client.requests, "get", lambda url, timeout=180: _Resp(200, content=b"kfmp4"))

    tool = _attach_session(KlingAIVideoTool.from_credentials(creds), storage=storage, user_id="u-kf")
    kf1 = types.SimpleNamespace(blob=b"\x89PNG\r\n\x1a\n1")
    kf2 = types.SimpleNamespace(blob=b"\x89PNG\r\n\x1a\n2")
    out = list(tool._invoke({"model": "kling-video-v4_0", "prompt": "smooth transition", "image": kf1, "last_frame": kf2}))
    assert out[0].message.blob == b"kfmp4"
    assert uploads == ["image.png", "tail_image.png"]
