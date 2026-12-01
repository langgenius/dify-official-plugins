"""Run scripts/verify_oauth.py end to end against a fake Feishu, with a fake browser."""

import importlib.util
import re
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

import pytest
import requests

from tests.fakes import FakeResponse
from tools import user_auth

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "verify_oauth.py"

if not SCRIPT.exists():
    pytest.skip("verify_oauth.py is intentionally excluded from the plugin package", allow_module_level=True)


def load_script():
    spec = importlib.util.spec_from_file_location("verify_oauth", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def fake_browser(port: int, stop: threading.Event):
    """Wait for the script's short link, follow it to the 'Feishu' authorize URL, then call back with a code."""
    opener = urllib.request.build_opener(NoRedirect)
    while not stop.is_set():
        link = getattr(fake_browser, "link", None)
        if link:
            try:
                opener.open(link)
            except urllib.error.HTTPError as e:
                authorize = e.headers["Location"]
                state = urllib.parse.parse_qs(urllib.parse.urlparse(authorize).query)["state"][0]
                fake_browser.authorize = authorize
                urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/feishu/callback?" + urllib.parse.urlencode({"state": state, "code": "c1"})
                )
                return
        time.sleep(0.05)


def test_script_end_to_end(monkeypatch, capsys):
    port = 18765
    issued = {"n": 0}
    used_refresh = set()

    def fake(method, url, **kw):
        if url.endswith("/auth/v3/tenant_access_token/internal"):
            return FakeResponse({"code": 0, "tenant_access_token": "t-abcdefgh", "expire": 7200})
        if url.endswith("/authen/v2/oauth/token"):
            body = kw["json"]
            if body["grant_type"] == "authorization_code":
                assert body["code"] == "c1" and body["code_verifier"]
            else:
                if body["refresh_token"] in used_refresh:
                    return FakeResponse({"code": 20064, "error": "invalid_grant", "error_description": "used"}, 400)
                used_refresh.add(body["refresh_token"])
            issued["n"] += 1
            n = issued["n"]
            return FakeResponse({"code": 0, "access_token": f"u-access-{n}", "refresh_token": f"ur-refresh-{n}",
                                 "expires_in": 7200, "refresh_token_expires_in": 604800, "scope": user_auth.SCOPE})
        if url.endswith("/authen/v1/user_info"):
            return FakeResponse({"code": 0, "data": {"name": "Alice", "email": "a@example.com", "open_id": "ou_a"}})
        if "/open-apis/" in url:
            return FakeResponse({"code": 0, "data": {}})
        raise AssertionError(f"unexpected call {method} {url}")

    monkeypatch.setattr(requests, "request", fake)
    monkeypatch.setattr(requests, "post", lambda url, **kw: fake("POST", url, **kw))
    monkeypatch.setattr(requests, "get", lambda url, **kw: fake("GET", url, **kw))
    monkeypatch.setenv("FEISHU_APP_ID", "cli_test")
    monkeypatch.setenv("FEISHU_APP_SECRET", "super-secret-value")
    monkeypatch.setenv("FEISHU_PORT", str(port))
    monkeypatch.setenv("FEISHU_NO_BROWSER", "1")

    script = load_script()
    monkeypatch.setattr(script, "SIGN_IN_TIMEOUT", 10)
    stop = threading.Event()
    # Capture the short link the script prints, then let the fake browser use it.
    real_print = print

    def spy_print(*args, **kwargs):
        text = " ".join(str(a) for a in args)
        found = re.search(rf"http://127\.0\.0\.1:{port}/feishu/callback\?start=\w+", text)
        if found:
            fake_browser.link = found.group(0)
        real_print(*args, **kwargs)

    monkeypatch.setattr("builtins.print", spy_print)
    fake_browser.link = None
    browser = threading.Thread(target=fake_browser, args=(port, stop), daemon=True)
    browser.start()
    try:
        assert script.main() == 0
    finally:
        stop.set()

    out = capsys.readouterr().out
    assert "0 failed" in out
    assert "super-secret-value" not in out and "u-access-1" not in out and "ur-refresh-1" not in out
    assert fake_browser.authorize.startswith("https://accounts.feishu.cn/open-apis/authen/v1/authorize?")
