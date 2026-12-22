"""
The plugin talks to the official Feishu / Lark Open Platform directly (no relay), and its classes load
the way the plugin runtime loads them. The same test file is used by every Feishu / Lark tool plugin.
"""

import importlib.util
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import pytest

PLUGIN = Path(__file__).resolve().parents[1]
CLIENT_FILE = next(p for p in [*PLUGIN.glob("*_api_utils.py"), *PLUGIN.glob("tools/*_api_utils.py")])


def load_client_module():
    spec = importlib.util.spec_from_file_location(f"{PLUGIN.name}_api_utils_under_test", CLIENT_FILE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module._token_cache.clear()
    return module


class FakeOpenPlatform:
    """Answers by (METHOD, path); records every request; fails on any other host."""

    def __init__(self, host: str):
        self.host = host
        self.routes: dict[tuple[str, str], list] = {}
        self.calls: list[dict] = []
        self.on("POST", "/open-apis/auth/v3/tenant_access_token/internal", {"code": 0, "tenant_access_token": "t-1", "expire": 7200})

    def on(self, method: str, path: str, *answers):
        self.routes.setdefault((method, path), []).extend(answers)
        return self

    def request(self, method, url, headers=None, params=None, json=None, timeout=None, **kwargs):
        assert url.startswith(self.host + "/open-apis/"), f"call left the official Open Platform: {url}"
        path = url[len(self.host) :]
        self.calls.append({"method": method, "path": path, "headers": headers or {}, "params": params or {}, "json": json, **kwargs})
        answers = self.routes.get((method, path))
        if not answers:
            raise AssertionError(f"unexpected {method} {path}")
        answer = answers.pop(0) if len(answers) > 1 else answers[0]
        if isinstance(answer, bytes):
            return httpx.Response(200, content=answer, headers={"content-type": "application/octet-stream"})
        if "code" not in answer:
            answer = {"code": 0, "msg": "success", "data": answer}
        return httpx.Response(200, json=answer)

    def api_calls(self):
        return [c for c in self.calls if not c["path"].endswith("tenant_access_token/internal")]


@pytest.fixture
def platform(monkeypatch):
    module = load_client_module()
    fake = FakeOpenPlatform(module.API_HOST)
    monkeypatch.setattr(httpx, "request", fake.request)
    request_class = getattr(module, "FeishuRequest", None) or getattr(module, "LarkRequest")
    return module, fake, request_class("cli_app", "secret")


def local_seconds(module, *args) -> int:
    return int(datetime(*args, tzinfo=ZoneInfo(module.DEFAULT_TIMEZONE)).timestamp())


# ── the plugin itself ─────────────────────────────────────────────────


def test_no_relay_anywhere_in_the_plugin():
    for path in PLUGIN.rglob("*"):
        if path.suffix in (".py", ".yaml", ".md", ".toml") and path != Path(__file__).resolve():
            assert "solutionsuite" not in path.read_text(encoding="utf-8"), path


def test_only_official_hosts():
    module = load_client_module()
    assert module.API_HOST in ("https://open.feishu.cn", "https://open.larksuite.com")


def test_plugin_classes_load():
    """Load the provider and every tool the way the plugin runtime does (exactly one subclass per file)."""
    script = """
import yaml
from dify_plugin import Tool, ToolProvider
from dify_plugin.core.utils.class_loader import load_single_subclass_from_source
def load(source, parent):
    return load_single_subclass_from_source(module_name=source[:-3].replace("/", "."), script_path=source, parent_type=parent)
manifest = yaml.safe_load(open("manifest.yaml", encoding="utf-8"))
for provider_file in manifest["plugins"]["tools"]:
    provider = yaml.safe_load(open(provider_file, encoding="utf-8"))
    load(provider["extra"]["python"]["source"], ToolProvider)
    for tool_file in provider["tools"]:
        load(yaml.safe_load(open(tool_file, encoding="utf-8"))["extra"]["python"]["source"], Tool)
from dify_plugin import Endpoint
for group_file in manifest["plugins"].get("endpoints", []):
    for endpoint_file in yaml.safe_load(open(group_file, encoding="utf-8"))["endpoints"]:
        load(yaml.safe_load(open(endpoint_file, encoding="utf-8"))["extra"]["python"]["source"], Endpoint)
print("ok")
"""
    result = subprocess.run([sys.executable, "-c", script], cwd=PLUGIN, capture_output=True, text=True)
    assert result.returncode == 0 and result.stdout.strip().endswith("ok"), result.stderr[-2000:]


# ── the client ────────────────────────────────────────────────────────


def test_token_is_fetched_once_and_sent_as_bearer(platform):
    module, fake, client = platform
    fake.on("GET", "/open-apis/bitable/v1/apps/bascn1", {"app": {"name": "B"}})
    client.get_base_info("bascn1")
    client.get_base_info("https://x.example.com/base/bascn1?table=tbl1")
    token_calls = [c for c in fake.calls if c["path"].endswith("tenant_access_token/internal")]
    assert len(token_calls) == 1
    assert token_calls[0]["json"] == {"app_id": "cli_app", "app_secret": "secret"}
    assert all(c["headers"]["Authorization"] == "Bearer t-1" for c in fake.api_calls())


def test_errors_carry_the_platform_message(platform):
    module, fake, client = platform
    fake.on("GET", "/open-apis/bitable/v1/apps/x", {"code": 91402, "msg": "NOTEXIST"})
    with pytest.raises(Exception, match="NOTEXIST"):
        client.get_base_info("x")


def test_wiki_link_resolves_to_the_object(platform):
    module, fake, client = platform
    fake.on("GET", "/open-apis/wiki/v2/spaces/get_node", {"node": {"obj_token": "doxREAL", "obj_type": "docx"}})
    fake.on("GET", "/open-apis/docx/v1/documents/doxREAL/raw_content", {"content": "hello"})
    assert client.get_document_content("https://x.example.com/wiki/wikNODE", "text") == "hello"


def test_create_document_with_markdown(platform):
    module, fake, client = platform
    fake.on("POST", "/open-apis/docx/v1/documents", {"document": {"document_id": "dox1", "title": "T"}})
    fake.on(
        "POST",
        "/open-apis/docx/v1/documents/blocks/convert",
        {"first_level_block_ids": ["b1"], "blocks": [{"block_id": "b1", "block_type": 31, "table": {"property": {"row_size": 1, "merge_info": [{}]}}}]},
    )
    fake.on("POST", "/open-apis/docx/v1/documents/dox1/blocks/dox1/descendant", {"document_revision_id": 2})
    fake.on("POST", "/open-apis/drive/v1/metas/batch_query", {"metas": [{"url": "https://x.example.com/docx/dox1"}]})
    result = client.create_document("T", "| a |\n|---|\n| 1 |", "https://x.example.com/drive/folder/fldF")
    assert result == {"title": "T", "url": "https://x.example.com/docx/dox1", "type": "docx", "token": "dox1"}
    create, convert, insert = fake.api_calls()[:3]
    assert create["json"] == {"title": "T", "folder_token": "fldF"}
    assert convert["json"]["content_type"] == "markdown"
    assert insert["json"]["children_id"] == ["b1"] and "index" not in insert["json"]
    assert "merge_info" not in insert["json"]["descendants"][0]["table"]["property"]


def test_write_document_at_start(platform):
    module, fake, client = platform
    fake.on("POST", "/open-apis/docx/v1/documents/blocks/convert", {"first_level_block_ids": ["b1"], "blocks": [{"block_id": "b1"}]})
    fake.on("POST", "/open-apis/docx/v1/documents/d1/blocks/d1/descendant", {})
    client.write_document("d1", "# hi", "start")
    assert fake.api_calls()[-1]["json"]["index"] == 0


def test_document_as_markdown(platform):
    module, fake, client = platform

    def run(text, **style):
        return {"text_run": {"content": text, "text_element_style": style}}

    blocks = [
        {"block_id": "p", "block_type": 1, "page": {"elements": [run("Title")]}, "children": ["h", "t", "u1", "o1", "o2", "c", "tb"]},
        {"block_id": "h", "block_type": 4, "heading2": {"elements": [run("Section")]}},
        {"block_id": "t", "block_type": 2, "text": {"elements": [run("bold", bold=True), run(" and "), run("link", link={"url": "https%3A%2F%2Fdify.ai"})]}},
        {"block_id": "u1", "block_type": 12, "bullet": {"elements": [run("item")]}},
        {"block_id": "o1", "block_type": 13, "ordered": {"elements": [run("one")]}},
        {"block_id": "o2", "block_type": 13, "ordered": {"elements": [run("two")]}},
        {"block_id": "c", "block_type": 14, "code": {"elements": [run("print(1)")], "style": {"language": 49}}},
        {"block_id": "tb", "block_type": 31, "table": {"cells": ["c1", "c2", "c3", "c4"], "property": {"column_size": 2}}},
        *[{"block_id": f"c{i}", "block_type": 32, "children": [f"x{i}"]} for i in range(1, 5)],
        *[{"block_id": f"x{i}", "block_type": 2, "text": {"elements": [run(v)]}} for i, v in zip(range(1, 5), "ABCD")],
    ]
    fake.on("GET", "/open-apis/docx/v1/documents/d1/blocks", {"items": blocks, "has_more": False})
    markdown = client.get_document_content("https://x.example.com/docx/d1")
    assert markdown.startswith("# Title")
    for expected in ["## Section", "**bold** and [link](https://dify.ai)", "- item", "1. one", "2. two", "```python\nprint(1)\n```", "| A | B |", "| C | D |"]:
        assert expected in markdown


def test_event_times_use_the_default_zone(platform):
    module, fake, client = platform
    fake.on("POST", "/open-apis/calendar/v4/calendars/primary", {"calendars": [{"calendar": {"calendar_id": "cal1"}}]})
    fake.on("POST", "/open-apis/calendar/v4/calendars/cal1/events", {"event": {"event_id": "e1"}})
    client.create_event("Sync", "", "2026-11-20 10:00:00", "2026-11-20 11:00:00", "none", True, False)
    body = fake.api_calls()[-1]["json"]
    assert body["start_time"] == {"timestamp": str(local_seconds(module, 2026, 11, 20, 10)), "timezone": module.DEFAULT_TIMEZONE}
    assert "vchat" not in body


def test_members_are_resolved_from_email_and_phone(platform):
    module, fake, client = platform
    fake.on("POST", "/open-apis/contact/v3/users/batch_get_id", {"user_list": [{"email": "a@x.com", "user_id": "ou_a"}, {"mobile": "+8613800000000", "user_id": "ou_b"}]})
    fake.on("POST", "/open-apis/task/v2/tasks/g1/add_members", {"task": {}})
    client.add_members("https://applink.example.com/client/todo/detail?guid=g1", "a@x.com, +8613800000000", "assignee")
    lookup, add = fake.api_calls()
    assert lookup["json"]["emails"] == ["a@x.com"] and lookup["json"]["mobiles"] == ["+8613800000000"]
    assert add["json"]["members"] == [{"id": "ou_a", "type": "user", "role": "assignee"}, {"id": "ou_b", "type": "user", "role": "assignee"}]


def test_unknown_contact_is_reported(platform):
    module, fake, client = platform
    fake.on("POST", "/open-apis/contact/v3/users/batch_get_id", {"user_list": [{"email": "who@x.com"}]})
    with pytest.raises(ValueError, match="who@x.com"):
        client.add_members("g1", "who@x.com", "follower")


def test_task_create_and_partial_update(platform):
    module, fake, client = platform
    fake.on("POST", "/open-apis/task/v2/tasks", {"task": {"guid": "g"}})
    fake.on("PATCH", "/open-apis/task/v2/tasks/g1", {"task": {}})
    client.create_task("T", "2026-11-20 10:00:00", "", "", "")
    assert fake.api_calls()[-1]["json"]["start"]["timestamp"] == str(local_seconds(module, 2026, 11, 20, 10) * 1000)
    client.update_task("g1", "New", "", "2026-11-21 18:00:00", "", "")
    body = fake.api_calls()[-1]["json"]
    assert set(body["task"]) == {"summary", "due"} and sorted(body["update_fields"]) == ["due", "summary"]


def test_records_by_table_name(platform):
    module, fake, client = platform
    fake.on("GET", "/open-apis/bitable/v1/apps/app1/tables", {"items": [{"table_id": "tbl9", "name": "Orders"}], "has_more": False})
    fake.on("POST", "/open-apis/bitable/v1/apps/app1/tables/tbl9/records/batch_create", {"records": [{"record_id": "r1"}]})
    assert client.add_records("https://x.example.com/base/app1", "", "Orders", '[{"Name": "A"}]', "open_id") == {"records": [{"record_id": "r1"}]}
    assert fake.api_calls()[-1]["json"] == {"records": [{"fields": {"Name": "A"}}]}


def test_delete_tables_by_name(platform):
    module, fake, client = platform
    fake.on("GET", "/open-apis/bitable/v1/apps/app1/tables", {"items": [{"table_id": "tbl1", "name": "Old"}], "has_more": False})
    fake.on("POST", "/open-apis/bitable/v1/apps/app1/tables/batch_delete", {})
    assert client.delete_tables("app1", "", '["Old"]') == {"deleted_table_ids": ["tbl1"]}


def test_sheet_ranges(platform):
    module, fake, client = platform
    sheets = {"sheets": [{"sheet_id": "s1", "title": "Data", "grid_properties": {"row_count": 10, "column_count": 3}}]}
    fake.on("GET", "/open-apis/sheets/v3/spreadsheets/sht1/sheets/query", sheets)
    fake.on("GET", "/open-apis/sheets/v2/spreadsheets/sht1/values/s1!A2:C4", {"valueRange": {"values": []}})
    fake.on("POST", "/open-apis/sheets/v2/spreadsheets/sht1/dimension_range", {"addCount": 2})
    fake.on("PUT", "/open-apis/sheets/v2/spreadsheets/sht1/values", {"updatedRange": "s1!A11:B12"})
    client.read_rows("https://x.example.com/sheets/sht1", "", "Data", 2, 3)
    client.add_rows("sht1", "s1", "", 2, '[["a","b"],[1,2]]')
    assert fake.api_calls()[-1]["json"]["valueRange"] == {"range": "s1!A11:B12", "values": [["a", "b"], [1, 2]]}


def test_webhook_only_to_official_bot_urls(platform, monkeypatch):
    module, fake, client = platform
    sent = {}

    def post(url, json=None, timeout=None):
        sent.update(url=url, json=json)
        return httpx.Response(200, json={"code": 0})

    monkeypatch.setattr(httpx, "post", post)
    with pytest.raises(ValueError):
        client.send_webhook_message("https://evil.example.com/open-apis/bot/v2/hook/x", "text", '{"text": "hi"}')
    client.send_webhook_message(f"https://{module.WEBHOOK_HOSTS[0]}/open-apis/bot/v2/hook/abc", "text", '{"text": "hi"}')
    assert sent["json"] == {"msg_type": "text", "content": {"text": "hi"}}


# ── OAuth credential (act as the person who authorized) ────────────────


def test_provider_offers_oauth():
    import yaml

    manifest = yaml.safe_load((PLUGIN / "manifest.yaml").read_text(encoding="utf-8"))
    provider = yaml.safe_load((PLUGIN / manifest["plugins"]["tools"][0]).read_text(encoding="utf-8"))
    schema = provider["oauth_schema"]
    assert [f["name"] for f in schema["client_schema"]][:2] == ["client_id", "client_secret"]
    assert {f["name"] for f in schema["credentials_schema"]} >= {"access_token", "refresh_token"}
    source = (PLUGIN / provider["extra"]["python"]["source"]).read_text(encoding="utf-8")
    assert "OpenPlatformOAuth" in source and 'OAUTH_SCOPES = "' in source


def test_oauth_credentials_act_as_the_user(platform):
    module, fake, _ = platform
    request_class = getattr(module, "FeishuRequest", None) or getattr(module, "LarkRequest")
    fake.on("GET", "/open-apis/bitable/v1/apps/app1", {"app": {}})
    request_class.from_credentials({"access_token": "u-token", "refresh_token": "r"}).get_base_info("app1")
    assert [c["headers"]["Authorization"] for c in fake.calls] == ["Bearer u-token"]


def test_oauth_people_need_open_ids(platform):
    module, fake, _ = platform
    request_class = getattr(module, "FeishuRequest", None) or getattr(module, "LarkRequest")
    user = request_class.from_credentials({"access_token": "u-token"})
    with pytest.raises(ValueError, match="open_id"):
        user.add_members("g1", "a@x.com", "assignee")
    fake.on("POST", "/open-apis/task/v2/tasks/g1/add_members", {"task": {}})
    user.add_members("g1", "ou_1, ou_2", "follower")
    assert fake.api_calls()[-1]["json"]["members"] == [{"id": "ou_1", "type": "user", "role": "follower"}, {"id": "ou_2", "type": "user", "role": "follower"}]


def test_oauth_flow(platform, monkeypatch):
    module, fake, _ = platform

    class Provider(module.OpenPlatformOAuth):
        OAUTH_SCOPES = "docx:document wiki:wiki"

    provider = Provider()
    system = {"client_id": "cli_app", "client_secret": "secret"}
    url = provider._oauth_get_authorization_url("https://dify.example.com/cb", system)
    assert url.startswith(module.ACCOUNTS_HOST + "/open-apis/authen/v1/authorize?")
    assert "scope=offline_access+docx%3Adocument+wiki%3Awiki" in url and "client_id=cli_app" in url

    posted = []
    answers = iter([{"code": 0, "access_token": "u1", "refresh_token": "r1", "expires_in": 7200}, {"code": 0, "access_token": "u2", "refresh_token": "r2", "expires_in": 7200}])

    def post(url, json=None, timeout=None):
        posted.append((url, json))
        return httpx.Response(200, json=next(answers))

    monkeypatch.setattr(httpx, "post", post)

    class Args(dict):
        pass

    request = type("R", (), {"args": Args(code="the-code")})()
    first = provider._oauth_get_credentials("https://dify.example.com/cb", system, request)
    assert first.credentials == {"access_token": "u1", "refresh_token": "r1"}
    assert posted[0][0] == module.API_HOST + "/open-apis/authen/v2/oauth/token"
    assert posted[0][1]["grant_type"] == "authorization_code" and posted[0][1]["code"] == "the-code"
    second = provider._oauth_refresh_credentials("https://dify.example.com/cb", system, first.credentials)
    assert second.credentials["refresh_token"] == "r2" and posted[1][1]["refresh_token"] == "r1"


# ── "Each user signs in" (every chat user acts as themselves) ──────────


class FakeStorage:
    def __init__(self):
        self.data = {}

    def set(self, key, value):
        self.data[key] = value

    def get(self, key):
        return self.data[key]

    def exist(self, key):
        return key in self.data

    def delete(self, key):
        self.data.pop(key, None)


def per_user_credentials(module, secret="secret"):
    return {
        "auth_mode": "per_user",
        "app_id": "cli_app",
        "app_secret": secret,
        "redirect_uri": f"https://dify.example.com/e/hook{module.CALLBACK_PATH}",
        "scopes": "docx:document",
    }


def fake_tool(credentials, storage, user_id="user-1"):
    from types import SimpleNamespace

    return SimpleNamespace(runtime=SimpleNamespace(credentials=credentials, user_id=user_id), session=SimpleNamespace(storage=storage))


def callback(module, storage, **query):
    from werkzeug.test import EnvironBuilder
    from werkzeug.wrappers import Request

    return module.handle_signin_callback(storage, Request(EnvironBuilder(query_string=query).get_environ()))


def sign_in(module, tool, monkeypatch, issued):
    """Run the whole sign-in for one user; returns the client the tool then gets."""
    from urllib.parse import parse_qs, urlparse

    request_class = getattr(module, "FeishuRequest", None) or getattr(module, "LarkRequest")
    with pytest.raises(module.SignInRequired) as first:
        request_class.for_tool(tool)
    link = str(first.value).rsplit("\n", 1)[-1]
    start = parse_qs(urlparse(link).query)["start"][0]
    redirect = callback(module, tool.session.storage, start=start)
    assert redirect.status_code == 302
    authorize = redirect.headers["Location"]
    assert authorize.startswith(module.ACCOUNTS_HOST + "/open-apis/authen/v1/authorize?")
    query = {k: v[0] for k, v in parse_qs(urlparse(authorize).query).items()}
    assert query["code_challenge_method"] == "S256" and query["scope"] == "offline_access docx:document"
    assert callback(module, tool.session.storage, state=query["state"], code="the-code").status_code == 200

    def post(url, json=None, timeout=None):
        assert url == module.API_HOST + "/open-apis/authen/v2/oauth/token"
        issued.append(json)
        n = len(issued)
        return httpx.Response(200, json={
            "code": 0,
            "access_token": f"user.token.{n}",
            "refresh_token": f"refresh.token.{n}",
            "expires_in": 7200,
            "scope": "offline_access docx:document",
        })

    monkeypatch.setattr(httpx, "post", post)
    return request_class.for_tool(tool)


def test_per_user_sign_in_then_calls_act_as_the_user(platform, monkeypatch):
    module, fake, _ = platform
    storage, issued = FakeStorage(), []
    client = sign_in(module, fake_tool(per_user_credentials(module), storage), monkeypatch, issued)
    assert issued[0]["grant_type"] == "authorization_code" and issued[0]["code_verifier"] and issued[0]["client_secret"] == "secret"
    fake.on("GET", "/open-apis/bitable/v1/apps/app1", {"app": {}})
    client.get_base_info("app1")
    assert fake.calls[-1]["headers"]["Authorization"] == "Bearer user.token.1"
    # Dots in the test tokens cannot occur in Fernet's URL-safe base64 output.
    assert storage.data
    for value in storage.data.values():
        assert b"user.token.1" not in value
        assert b"refresh.token.1" not in value


def test_per_user_tokens_are_per_user_and_tied_to_the_secret(platform, monkeypatch):
    module, fake, _ = platform
    storage, issued = FakeStorage(), []
    sign_in(module, fake_tool(per_user_credentials(module), storage, "alice"), monkeypatch, issued)
    request_class = getattr(module, "FeishuRequest", None) or getattr(module, "LarkRequest")
    with pytest.raises(module.SignInRequired):
        request_class.for_tool(fake_tool(per_user_credentials(module), storage, "bob"))
    with pytest.raises(module.SignInRequired):
        request_class.for_tool(fake_tool(per_user_credentials(module, "rotated"), storage, "alice"))


def test_revoked_user_token_hands_out_a_new_link(platform, monkeypatch):
    module, fake, _ = platform
    client = sign_in(module, fake_tool(per_user_credentials(module), FakeStorage()), monkeypatch, [])
    fake.on("GET", "/open-apis/bitable/v1/apps/app1", {"code": 99991668, "msg": "token invalid"})
    with pytest.raises(module.SignInRequired, match=module.CALLBACK_PATH):
        client.get_base_info("app1")


def test_sign_in_link_becomes_the_tool_answer(platform):
    module, _, _ = platform

    class Base:
        def invoke(self, parameters):
            raise module.SignInRequired("Sign in here:\nhttps://link")
            yield  # pragma: no cover

    class Tool(module.SignInAware, Base):
        def create_text_message(self, text):
            return ("text", text)

    assert list(Tool().invoke({})) == [("text", "Sign in here:\nhttps://link")]


def test_forwarded_link_can_be_cancelled(platform, monkeypatch):
    module, _, _ = platform
    from urllib.parse import parse_qs, urlparse

    storage = FakeStorage()
    tool = fake_tool(per_user_credentials(module), storage)
    request_class = getattr(module, "FeishuRequest", None) or getattr(module, "LarkRequest")
    with pytest.raises(module.SignInRequired) as first:
        request_class.for_tool(tool)
    start = parse_qs(urlparse(str(first.value).rsplit("\n", 1)[-1]).query)["start"][0]
    state = parse_qs(urlparse(callback(module, storage, start=start).headers["Location"]).query)["state"][0]
    assert callback(module, storage, state=state, cancel="1").status_code == 200
    with pytest.raises(module.UserAuthError, match="cancelled"):
        request_class.for_tool(tool)
    assert callback(module, storage, state="x" * 30, code="c").status_code == 400


def test_per_user_credential_needs_a_callback_url(platform):
    module, _, _ = platform
    from dify_plugin.errors.tool import ToolProviderCredentialValidationError

    credentials = per_user_credentials(module)
    credentials["redirect_uri"] = "http://localhost/e/hook" + module.CALLBACK_PATH
    with pytest.raises(ToolProviderCredentialValidationError, match="localhost"):
        module.auth(credentials) if hasattr(module, "auth") else module.lark_auth(credentials)


def test_no_required_setting_without_default():
    """A required `form: form` parameter without a default breaks every Agent that adds the tool and leaves it unset."""
    import yaml

    for tool_file in (PLUGIN / "tools").glob("*.yaml"):
        for p in yaml.safe_load(tool_file.read_text(encoding="utf-8")).get("parameters") or []:
            assert not (p.get("form") == "form" and p.get("required") and "default" not in p), f"{tool_file.name}: {p['name']}"


# ── scaffold (dify plugin init, CLI 0.6.15) conformance ────────────────

LANGS = {"en_US", "zh_Hans", "ja_JP", "ko_KR"}


def test_packaged_plugin_layout():
    import yaml

    for rel in ("main.py", "manifest.yaml", "PRIVACY.md", "README.md", "GUIDE.md", ".difyignore", ".env.example",
                "pyproject.toml", "requirements.txt", "_assets/icon.svg", "_assets/icon-dark.svg"):
        assert (PLUGIN / rel).exists(), rel
    manifest = yaml.safe_load((PLUGIN / "manifest.yaml").read_text(encoding="utf-8"))
    assert list(manifest)[:4] == ["version", "type", "author", "name"]
    # the packager parses created_at as RFC 3339 ("2024-09-20T08:03:44Z"); a space instead of "T" fails packaging
    import re as _re

    assert _re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?(Z|[+-]\d\d:\d\d)", str(manifest["created_at"])), manifest["created_at"]
    assert manifest["privacy"] == "PRIVACY.md" and manifest["resource"]["memory"] == 268435456
    assert manifest["meta"]["runner"] == {"language": "python", "version": "3.12", "entrypoint": "main"}
    assert manifest["meta"]["minimum_dify_version"]
    assert "!!!" not in (PLUGIN / "PRIVACY.md").read_text(encoding="utf-8"), "scaffold placeholder left in PRIVACY.md"
    assert "dify-plugin>=0.11.1,<0.12.0" in (PLUGIN / "pyproject.toml").read_text(encoding="utf-8")
    assert "dify-plugin>=0.11.1,<0.12.0" in (PLUGIN / "requirements.txt").read_text(encoding="utf-8")
    readme = (PLUGIN / "README.md").read_text(encoding="utf-8")
    assert not any("\u4e00" <= ch <= "\u9fff" for ch in readme), "README.md must be English only"


def test_every_label_has_four_languages():
    import yaml

    def walk(node, where):
        if isinstance(node, dict):
            if isinstance(node.get("en_US"), str):
                assert set(node) == LANGS and all(node[k] for k in LANGS), f"{where}: {sorted(node)}"
            for v in node.values():
                walk(v, where)
        elif isinstance(node, list):
            for v in node:
                walk(v, where)

    for f in [PLUGIN / "manifest.yaml", *PLUGIN.glob("provider/*.yaml"), *PLUGIN.glob("tools/*.yaml")]:
        walk(yaml.safe_load(f.read_text(encoding="utf-8")), f.name)


# ── document tools ─────────────────────────────────────────────────────


def _doc(blocks):
    root = {"block_id": "d1", "block_type": 1, "page": {"elements": []}, "children": [b["block_id"] for b in blocks if b.get("top", True)]}
    return [root, *[{k: v for k, v in b.items() if k != "top"} for b in blocks]]


def _run(text, **style):
    return {"text_run": {"content": text, "text_element_style": style}}


def test_search_documents(platform):
    module, fake, client = platform
    fake.on("POST", "/open-apis/search/v2/doc_wiki/search", {"res_units": [{"title_highlighted": "<h>Q3</h> plan", "summary_highlighted": "x", "entity_type": "DOC", "result_meta": {"token": "dox1", "url": "https://x/docx/dox1", "doc_types": "DOCX", "owner_name": "A"}}], "has_more": False, "total": 1})
    res = client.search_documents("Q3", "docx, sheet")
    assert res["items"][0] == {"title": "Q3 plan", "summary": "x", "type": "DOCX", "token": "dox1", "url": "https://x/docx/dox1", "owner": "A", "update_time": None}
    assert fake.api_calls()[-1]["json"]["doc_filter"] == {"doc_types": ["DOCX", "SHEET"]}


def test_replace_text(platform):
    module, fake, client = platform
    blocks = _doc([{"block_id": "t1", "block_type": 2, "text": {"elements": [_run("Q3 plan for Q3"), _run(" bold", bold=True)]}},
                   {"block_id": "t2", "block_type": 2, "text": {"elements": [_run("nothing")]}}])
    fake.on("GET", "/open-apis/docx/v1/documents/d1/blocks", {"items": blocks, "has_more": False})
    fake.on("PATCH", "/open-apis/docx/v1/documents/d1/blocks/batch_update", {})
    assert client.replace_text("d1", "Q3", "Q4") == {"document_id": "d1", "replacements": 2, "blocks_changed": 1}
    request = fake.api_calls()[-1]["json"]["requests"][0]
    assert request["block_id"] == "t1" and request["update_text_elements"]["elements"][0]["text_run"]["content"] == "Q4 plan for Q4"


def test_insert_and_delete_by_heading(platform):
    module, fake, client = platform
    blocks = _doc([
        {"block_id": "h1", "block_type": 3, "heading1": {"elements": [_run("Intro")]}},
        {"block_id": "p1", "block_type": 2, "text": {"elements": [_run("a")]}},
        {"block_id": "h2", "block_type": 4, "heading2": {"elements": [_run("Details")]}},
        {"block_id": "p2", "block_type": 2, "text": {"elements": [_run("b")]}},
        {"block_id": "h3", "block_type": 3, "heading1": {"elements": [_run("Next")]}},
    ])
    fake.on("GET", "/open-apis/docx/v1/documents/d1/blocks", {"items": blocks, "has_more": False})
    fake.on("POST", "/open-apis/docx/v1/documents/blocks/convert", {"first_level_block_ids": ["n1"], "blocks": [{"block_id": "n1"}]})
    fake.on("POST", "/open-apis/docx/v1/documents/d1/blocks/d1/descendant", {})
    fake.on("DELETE", "/open-apis/docx/v1/documents/d1/blocks/d1/children/batch_delete", {})
    assert client.insert_content("d1", "new", "Intro")["index"] == 4  # end of Intro's section, before "Next"
    assert client.insert_content("d1", "new", "## Details", "after_heading")["index"] == 3
    assert client.delete_content("d1", heading="Details") == {"document_id": "d1", "deleted_blocks": 2}
    assert fake.api_calls()[-1]["json"] == {"start_index": 2, "end_index": 4}
    with pytest.raises(ValueError, match="Headings: Intro, Details, Next"):
        client.insert_content("d1", "x", "Missing")


def test_share_member_kinds(platform):
    module, fake, client = platform
    fake.on("POST", "/open-apis/drive/v1/permissions/d1/members", {"member": {}})
    client.share_document("d1", "a@x.com", "edit")
    client.share_document("d1", "oc_123", "view", False)
    first, second = fake.api_calls()[-2:]
    assert first["json"] == {"member_type": "email", "member_id": "a@x.com", "perm": "edit", "type": "user"}
    assert second["json"]["member_type"] == "openchat" and second["params"]["need_notification"] == "false"
    with pytest.raises(ValueError):
        client.share_document("d1", "someone", "view")


def test_export_and_import(platform, monkeypatch):
    module, fake, client = platform
    monkeypatch.setattr(module.time, "sleep", lambda s: None)
    fake.on("POST", "/open-apis/drive/v1/export_tasks", {"ticket": "tk"})
    fake.on("GET", "/open-apis/drive/v1/export_tasks/tk", {"result": {"job_status": 2}}, {"result": {"job_status": 0, "file_token": "ft", "file_name": "Plan"}})
    fake.on("GET", "/open-apis/drive/v1/export_tasks/file/ft/download", b"PDFDATA")
    content, name, mime = client.export_document("d1", "pdf")
    assert (content, name, mime) == (b"PDFDATA", "Plan.pdf", "application/pdf")

    fake.on("POST", "/open-apis/drive/v1/medias/upload_all", {"file_token": "up1"})
    fake.on("POST", "/open-apis/drive/v1/import_tasks", {"ticket": "it"})
    fake.on("GET", "/open-apis/drive/v1/import_tasks/it", {"result": {"job_status": 0, "token": "dox9", "url": "https://x/docx/dox9"}})
    assert client.import_document(b"# Hi", "notes.markdown") == {"document_id": "dox9", "url": "https://x/docx/dox9", "title": "notes"}
    upload = next(c for c in fake.api_calls() if c["path"].endswith("upload_all"))
    assert upload["data"]["parent_type"] == "ccm_import_open" and '"file_extension": "md"' in upload["data"]["extra"]
    with pytest.raises(ValueError):
        client.import_document(b"x", "image.png")
