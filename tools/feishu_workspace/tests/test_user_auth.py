import json
import time
import urllib.parse
from types import SimpleNamespace

import pytest
from werkzeug.test import EnvironBuilder
from werkzeug.wrappers import Request

from endpoints.signin_callback import SignInCallbackEndpoint
from tests.fakes import APP, OAUTH, PER_USER, FakeHttp, FakeResponse, FakeStorage
from tools import user_auth
from tools.feishu_client import FeishuError, auth_mode, feishu_request, resolve_context

TOKEN_URL = "https://open.feishu.cn/open-apis/authen/v2/oauth/token"
USERINFO = "https://open.feishu.cn/open-apis/authen/v1/user_info"


def make_tool(storage, user_id="user-1", credentials=PER_USER):
    return SimpleNamespace(
        runtime=SimpleNamespace(credentials=credentials, user_id=user_id), session=SimpleNamespace(storage=storage)
    )


@pytest.fixture
def feishu(monkeypatch):
    """Fake Feishu: the token endpoint issues access-N / refresh-N, rotating the refresh token every time."""
    http = FakeHttp()
    http.on("GET", USERINFO, {"code": 0, "data": {"name": "Alice", "enterprise_email": "alice@example.com", "open_id": "ou_a"}})
    http.token_responses = []
    counter = {"n": 0}

    def route(method, url, **kw):
        if url.endswith("/open-apis/authen/v2/oauth/token"):
            http.calls.append(SimpleNamespace(method=method, url=url, **kw))
            if http.token_responses:
                return http.token_responses.pop(0)
            counter["n"] += 1
            n = counter["n"]
            return FakeResponse({"code": 0, "access_token": f"u-access-{n}", "refresh_token": f"ur-refresh-{n}",
                                 "expires_in": 7200, "refresh_token_expires_in": 604800, "token_type": "Bearer",
                                 "scope": user_auth.SCOPE})
        return http(method, url, **kw)

    import requests

    monkeypatch.setattr(requests, "get", lambda url, **kw: route("GET", url, **kw))
    monkeypatch.setattr(requests, "post", lambda url, **kw: route("POST", url, **kw))
    monkeypatch.setattr(requests, "request", route)
    http.token_calls = lambda: [c for c in http.calls if c.url.endswith("/oauth/token")]
    return http


def short_link(tool) -> str:
    with pytest.raises(FeishuError) as exc:
        resolve_context(tool.runtime.credentials, tool=tool)
    return exc.value.args[0].rsplit("\n", 1)[-1]


def call_callback(storage, query):
    request = Request(EnvironBuilder(path="/feishu/callback", query_string=query).get_environ())
    return SignInCallbackEndpoint(SimpleNamespace(storage=storage)).invoke(request, {}, {})


def follow(storage, link) -> str:
    """Open the short link the agent hands out; returns the Feishu authorize URL it redirects to."""
    start = urllib.parse.parse_qs(urllib.parse.urlparse(link).query)["start"][0]
    response = call_callback(storage, {"start": start})
    assert response.status_code == 302
    return response.headers["Location"]


def query_of(url: str) -> dict:
    return {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlparse(url).query).items()}


def sign_in(feishu, storage, user_id="user-1", credentials=PER_USER):
    tool = make_tool(storage, user_id, credentials)
    authorize = follow(storage, short_link(tool))
    call_callback(storage, {"state": query_of(authorize)["state"], "code": "the-code"})
    ctx = resolve_context(credentials, tool=tool)
    return tool, ctx


def test_modes():
    assert auth_mode(PER_USER) == "per_user"
    assert auth_mode(APP) == "app"
    assert auth_mode(OAUTH) == "oauth"
    assert auth_mode({k: v for k, v in PER_USER.items() if k != "auth_mode"}) == "per_user"


def test_first_call_hands_out_a_short_link_to_feishu_with_pkce(feishu):
    storage = FakeStorage()
    link = short_link(make_tool(storage))
    assert link.startswith(PER_USER["redirect_uri"] + "?start=")
    authorize = follow(storage, link)
    assert authorize.startswith("https://accounts.feishu.cn/open-apis/authen/v1/authorize?")
    q = query_of(authorize)
    assert q["client_id"] == "cli_test" and q["redirect_uri"] == PER_USER["redirect_uri"]
    assert q["code_challenge_method"] == "S256" and len(q["code_challenge"]) == 43
    assert q["scope"].split()[0] == "offline_access" and "docx:document" in q["scope"]
    assert user_auth.is_valid_state(q["state"])


def test_callback_then_next_call_redeems_code_with_verifier(feishu):
    storage = FakeStorage()
    tool, ctx = sign_in(feishu, storage)
    assert ctx.access_token == "u-access-1" and ctx.identity == "user"
    (call,) = feishu.token_calls()
    body = call.json
    assert body["grant_type"] == "authorization_code" and body["code"] == "the-code"
    assert body["client_secret"] == "s3cret" and len(body["code_verifier"]) > 43
    assert tool._signed_in_as == "Alice <alice@example.com>"
    # Nothing readable in storage: tokens are encrypted, sign-in state is cleaned up.
    blob = b"".join(storage.data.values())
    assert b"u-access-1" not in blob and b"ur-refresh-1" not in blob
    assert not any(k.startswith("signin/") for k in storage.data)
    # Signed in: no more token calls.
    assert resolve_context(PER_USER, tool=make_tool(storage)).access_token == "u-access-1"
    assert len(feishu.token_calls()) == 1


def test_returning_before_signing_in_repeats_the_same_link(feishu):
    storage = FakeStorage()
    tool = make_tool(storage)
    link = short_link(tool)
    with pytest.raises(FeishuError) as exc:
        resolve_context(PER_USER, tool=tool)
    assert "not been completed" in str(exc.value) and link in str(exc.value)


def test_refresh_rotates_the_single_use_refresh_token(feishu, monkeypatch):
    storage = FakeStorage()
    sign_in(feishu, storage)
    later = time.time() + 7200
    monkeypatch.setattr(time, "time", lambda: later)
    assert resolve_context(PER_USER, tool=make_tool(storage)).access_token == "u-access-2"
    assert feishu.token_calls()[-1].json == {
        "grant_type": "refresh_token", "refresh_token": "ur-refresh-1", "client_id": "cli_test", "client_secret": "s3cret"
    }
    later += 7200
    assert resolve_context(PER_USER, tool=make_tool(storage)).access_token == "u-access-3"
    assert feishu.token_calls()[-1].json["refresh_token"] == "ur-refresh-2"


def test_revoked_refresh_token_starts_a_new_sign_in(feishu, monkeypatch):
    storage = FakeStorage()
    sign_in(feishu, storage)
    later = time.time() + 7200
    monkeypatch.setattr(time, "time", lambda: later)
    feishu.token_responses.append(FakeResponse({"code": 20064, "error": "invalid_grant", "error_description": "revoked"}, 400))
    link = short_link(make_tool(storage))
    assert "?start=" in link


def test_concurrent_refresh_uses_the_token_the_other_call_stored(feishu, monkeypatch):
    storage = FakeStorage()
    tool, _ = sign_in(feishu, storage)
    later = time.time() + 7200
    monkeypatch.setattr(time, "time", lambda: later)
    from tools.user_auth import UserSignIn

    stale = UserSignIn(PER_USER, "user-1", storage)
    old = stale.store.load("token")
    # Another request refreshed first: ur-refresh-1 is used up, its result is in storage.
    assert resolve_context(PER_USER, tool=make_tool(storage)).access_token == "u-access-2"
    feishu.token_responses.append(FakeResponse({"code": 20064, "error": "invalid_grant"}, 400))
    assert stale._refresh(old) == "u-access-2"


def test_expired_refresh_token_skips_the_refresh_call(feishu, monkeypatch):
    storage = FakeStorage()
    sign_in(feishu, storage)
    later = time.time() + 604800 + 10
    monkeypatch.setattr(time, "time", lambda: later)
    calls = len(feishu.token_calls())
    assert "?start=" in short_link(make_tool(storage))
    assert len(feishu.token_calls()) == calls


@pytest.mark.parametrize("answer", [FakeResponse({"code": 99991668, "msg": "Invalid access token"}, 400),
                                    FakeResponse({"code": 99991677, "msg": "token expired"}, 401)])
def test_rejected_user_token_hands_out_a_new_link(feishu, answer):
    storage = FakeStorage()
    _, ctx = sign_in(feishu, storage)
    feishu.on("GET", "/open-apis/im/v1/chats", answer)
    with pytest.raises(FeishuError) as exc:
        feishu_request(ctx, "GET", "/open-apis/im/v1/chats")
    assert "?start=" in str(exc.value)


def test_users_do_not_share_tokens(feishu):
    storage = FakeStorage()
    sign_in(feishu, storage, "user-1")
    assert "?start=" in short_link(make_tool(storage, "user-2"))


def test_rotating_the_app_secret_signs_everyone_out(feishu):
    storage = FakeStorage()
    sign_in(feishu, storage)
    assert "?start=" in short_link(make_tool(storage, credentials={**PER_USER, "client_secret": "new"}))


def test_lark_region_uses_larksuite_hosts(feishu):
    storage = FakeStorage()
    lark = {**PER_USER, "region": "lark"}
    authorize = follow(storage, short_link(make_tool(storage, credentials=lark)))
    assert authorize.startswith("https://accounts.larksuite.com/")
    call_callback(storage, {"state": query_of(authorize)["state"], "code": "c"})
    ctx = resolve_context(lark, tool=make_tool(storage, credentials=lark))
    assert ctx.base_url == "https://open.larksuite.com"
    assert feishu.token_calls()[-1].url == "https://open.larksuite.com/open-apis/authen/v2/oauth/token"


def test_missing_scopes_are_reported(feishu):
    storage = FakeStorage()
    feishu.token_responses.append(FakeResponse({"code": 0, "access_token": "u", "refresh_token": "r", "expires_in": 7200,
                                                "scope": "offline_access docx:document"}))
    tool = make_tool(storage)
    authorize = follow(storage, short_link(tool))
    call_callback(storage, {"state": query_of(authorize)["state"], "code": "c"})
    with pytest.raises(FeishuError) as exc:
        resolve_context(PER_USER, tool=tool)
    assert "im:message" in str(exc.value) and "developer console" in str(exc.value)


def test_expired_code_starts_over(feishu):
    storage = FakeStorage()
    tool = make_tool(storage)
    authorize = follow(storage, short_link(tool))
    call_callback(storage, {"state": query_of(authorize)["state"], "code": "c"})
    feishu.token_responses.append(FakeResponse({"code": 20003, "error": "invalid_grant", "error_description": "expired"}, 400))
    with pytest.raises(FeishuError) as exc:
        resolve_context(PER_USER, tool=tool)
    assert "sign-in had expired" in str(exc.value) and "?start=" in str(exc.value)


# ── callback endpoint ─────────────────────────────────────────────────

def test_callback_rejects_unknown_state():
    response = call_callback(FakeStorage(), {"state": "x" * 43, "code": "c"})
    assert response.status_code == 400


def test_callback_rejects_expired_link(feishu, monkeypatch):
    storage = FakeStorage()
    authorize = follow(storage, short_link(make_tool(storage)))
    later = time.time() + 16 * 60
    monkeypatch.setattr(time, "time", lambda: later)
    assert call_callback(storage, {"state": query_of(authorize)["state"], "code": "c"}).status_code == 400


def test_denied_consent_is_reported_to_the_chat(feishu):
    storage = FakeStorage()
    tool = make_tool(storage)
    authorize = follow(storage, short_link(tool))
    response = call_callback(storage, {"state": query_of(authorize)["state"], "error": "access_denied"})
    assert response.status_code == 400
    with pytest.raises(FeishuError) as exc:
        resolve_context(PER_USER, tool=tool)
    assert "access_denied" in str(exc.value)


def test_someone_else_can_cancel_a_forwarded_link(feishu):
    storage = FakeStorage()
    tool = make_tool(storage)
    state = query_of(follow(storage, short_link(tool)))["state"]
    page = call_callback(storage, {"state": state, "code": "c"}).get_data(as_text=True)
    assert "cancel this sign-in" in page
    call_callback(storage, {"state": state, "cancel": "1"})
    with pytest.raises(FeishuError) as exc:
        resolve_context(PER_USER, tool=tool)
    assert "cancelled" in str(exc.value)
    assert feishu.token_calls() == []


def test_callback_page_escapes_the_error_text(feishu):
    storage = FakeStorage()
    state = query_of(follow(storage, short_link(make_tool(storage))))["state"]
    page = call_callback(storage, {"state": state, "error": "<script>x</script>"}).get_data(as_text=True)
    assert "<script>" not in page


def test_sign_out(feishu):
    from tools.user_auth import UserSignIn

    storage = FakeStorage()
    sign_in(feishu, storage)
    s = UserSignIn(PER_USER, "user-1", storage)
    assert s.account() == "Alice <alice@example.com>"
    assert s.sign_out() is True
    assert not any(k.startswith("user/") for k in storage.data)
    assert "?start=" in short_link(make_tool(storage))
