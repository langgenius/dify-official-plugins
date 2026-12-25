"""New Messages and Chat Context: search -> fetch -> names, normalized and oldest first."""

import json

import pytest

from fakes import API, APP, OAUTH, FakeHttp, make_tool, run
from tools.chat_context import ChatContextTool
from tools.inbox_util import message_text
from tools.new_messages import NewMessagesTool

ME = "ou_me"


def msg(mid, chat, sender, text, ms, mentions=None, msg_type="text", thread=""):
    content = json.dumps({"text": text}) if msg_type == "text" else text
    return {"message_id": mid, "chat_id": chat, "msg_type": msg_type, "create_time": str(ms), "thread_id": thread,
            "sender": {"id": sender, "sender_type": "user"}, "mentions": mentions or [], "body": {"content": content}}


@pytest.fixture
def http(monkeypatch):
    return FakeHttp().install(monkeypatch)


def test_message_text_variants():
    at = [{"key": "@_user_1", "id": ME, "name": "Yang"}]
    assert message_text("text", json.dumps({"text": "@_user_1 quote by Friday"}), at) == "@Yang quote by Friday"
    post = {"title": "Weekly", "content": [[{"tag": "text", "text": "see "}, {"tag": "a", "text": "doc", "href": "https://x"}],
                                           [{"tag": "at", "user_id": ME, "user_name": "Yang"}, {"tag": "text", "text": " please"}]]}
    assert message_text("post", json.dumps(post), []) == "Weekly\nsee doc (https://x)\n@Yang please"
    assert message_text("post", json.dumps({"zh_cn": post}), []).startswith("Weekly")
    assert message_text("file", json.dumps({"file_name": "contract.pdf"}), []) == "[文件] contract.pdf"
    assert message_text("image", json.dumps({"image_key": "k"}), []) == "[图片]"
    assert message_text("interactive", json.dumps({"header": {"title": {"content": "Alert"}}}), []).startswith("[卡片] Alert")


def test_new_messages_searches_fetches_and_names(http):
    http.on("POST", "/im/v1/messages/search",
            {"code": 0, "data": {"items": [{"meta_data": {"message_id": "om_2", "is_p2p_chat": False}}], "has_more": True, "page_token": "p2"}},
            {"code": 0, "data": {"items": [{"meta_data": {"message_id": "om_1", "is_p2p_chat": True}}], "has_more": False}})
    http.on("GET", "/authen/v1/user_info", {"code": 0, "data": {"open_id": ME, "name": "Yang"}})
    http.on("GET", "/im/v1/messages/om_1", {"code": 0, "data": {"items": [msg("om_1", "oc_p", "ou_a", "can you send the cert?", 1796190000000)]}})
    http.on("GET", "/im/v1/messages/om_2", {"code": 0, "data": {"items": [
        msg("om_2", "oc_g", "ou_b", "@_user_1 review this", 1796190060000, [{"key": "@_user_1", "id": ME, "name": "Yang"}])]}})
    http.on("POST", "/contact/v3/users/basic_batch", {"code": 0, "data": {"users": [{"user_id": "ou_a", "name": "Jong"}, {"user_id": "ou_b", "name": "Mei"}]}})
    http.on("GET", "/im/v1/chats/oc_p", {"code": 0, "data": {"name": "", "chat_mode": "p2p"}})
    http.on("GET", "/im/v1/chats/oc_g", {"code": 0, "data": {"name": "Sales JP", "chat_mode": "group"}})

    tool = make_tool(NewMessagesTool, OAUTH)
    out = run(tool, {"start_time": "2026-12-02T10:00:00+09:00", "end_time": "2026-12-02T10:05:00+09:00", "chat_type": "all"})
    items = out.vars["items"]
    assert [x["message_id"] for x in items] == ["om_1", "om_2"]  # oldest first
    assert items[0]["chat_type"] == "p2p" and items[0]["chat_name"] == "Jong" and items[0]["sender_name"] == "Jong"
    assert items[1]["chat_name"] == "Sales JP" and items[1]["mentions_me"] and items[1]["text"] == "@Yang review this"
    assert out.vars["count"] == 2 and out.vars["me_open_id"] == ME and out.vars["success"] is True
    search = [c for c in http.calls if c.url.endswith("/im/v1/messages/search")]
    assert len(search) == 2 and search[1].params["page_token"] == "p2"
    body = search[0].json
    assert body["query"] == "" and body["filter"]["time_range"]["start_time"].startswith("2026-12-02T")
    assert "chat_type" not in body["filter"]


def test_new_messages_filters_and_rejects_bad_window(http):
    http.on("POST", "/im/v1/messages/search", {"code": 0, "data": {"items": [], "has_more": False}})
    http.on("GET", "/authen/v1/user_info", {"code": 0, "data": {"open_id": ME, "name": "Yang"}})
    out = run(make_tool(NewMessagesTool, OAUTH), {"start_time": "2026-12-02T10:00:00+09:00", "chat_type": "p2p", "only_at_me": True})
    body = [c for c in http.calls if c.url.endswith("/im/v1/messages/search")][0].json
    assert body["filter"]["chat_type"] == "p2p" and body["filter"]["is_at_me"] is True
    assert out.vars["count"] == 0
    bad = run(make_tool(NewMessagesTool, OAUTH), {"start_time": "2026-12-02T10:00:00+09:00", "end_time": "2026-12-02T09:00:00+09:00"})
    assert bad.vars["success"] is False and "later" in bad.vars["error"]


def test_chat_context_thread_is_filtered_by_time(http):
    http.on("GET", "/authen/v1/user_info", {"code": 0, "data": {"open_id": ME, "name": "Yang"}})
    http.on("GET", "/im/v1/messages", {"code": 0, "data": {"items": [
        msg("om_1", "oc_g", "ou_b", "root", 1796190000000, thread="omt_1"),
        msg("om_2", "oc_g", ME, "I will check", 1796190060000, thread="omt_1"),
        msg("om_3", "oc_g", "ou_b", "later", 1796190600000, thread="omt_1")]}})
    http.on("POST", "/contact/v3/users/basic_batch", {"code": 0, "data": {"users": [{"user_id": "ou_b", "name": "Mei"}]}})
    http.on("GET", "/im/v1/chats/oc_g", {"code": 0, "data": {"name": "Sales JP", "chat_mode": "group"}})
    out = run(make_tool(ChatContextTool, OAUTH), {"chat_id": "oc_g", "thread_id": "omt_1", "before_time": "1796190100"})
    assert [(x["sender_name"], x["text"]) for x in out.vars["items"]] == [("Mei", "root"), ("你", "I will check")]
    call = [c for c in http.calls if c.url.endswith("/im/v1/messages")][0]
    assert call.params["container_id_type"] == "thread" and call.params["container_id"] == "omt_1"


def test_inbox_tools_need_a_person(http):
    http.on("POST", "/auth/v3/tenant_access_token/internal", {"code": 0, "tenant_access_token": "t-1"})
    out = run(make_tool(NewMessagesTool, APP), {"start_time": "2026-12-02T10:00:00+09:00"})
    assert out.vars["success"] is False and "acts as a person" in out.vars["error"]
    assert not any(c.url.startswith(API + "/im/") for c in http.calls)
