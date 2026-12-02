"""Search Documents: request body per scope / filter, unchanged default request and result shape, input checks."""

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools import search_documents as tool_module
from tools.search_documents import (
    SEARCH_PATH,
    SearchDocumentsTool,
    build_search_body,
    to_result,
)


def test_default_request_is_unchanged():
    assert build_search_body({"query": "Q3", "doc_types": "docx, sheet"}) == {
        "query": "Q3",
        "page_size": 20,
        "doc_filter": {"doc_types": ["DOCX", "SHEET"]},
        "wiki_filter": {"doc_types": ["DOCX", "SHEET"]},
    }
    assert build_search_body({"query": "Q3"}) == {"query": "Q3", "page_size": 20, "doc_filter": {}, "wiki_filter": {}}


def test_scope_filters_sort_and_paging():
    body = build_search_body({"query": "OKR", "scope": "wiki", "only_title": True, "sort": "edit_time", "page_size": 50, "page_token": "p2"})
    assert body == {"query": "OKR", "page_size": 20, "page_token": "p2", "wiki_filter": {"only_title": True, "sort_type": "EDIT_TIME"}}
    assert build_search_body({"query": "OKR", "scope": "docs"}) == {"query": "OKR", "page_size": 20, "doc_filter": {}}
    body = build_search_body({"query": "OKR", "space_ids": "sp_1，sp_2"})
    assert "doc_filter" not in body and body["wiki_filter"] == {"space_ids": ["sp_1", "sp_2"]}
    body = build_search_body({"query": "", "folder_tokens": "fld_1", "sort": "create_time"})
    assert "wiki_filter" not in body and body["doc_filter"] == {"sort_type": "CREATE_TIME", "folder_tokens": ["fld_1"]}


@pytest.mark.parametrize(
    "params, message",
    [
        ({"query": "请问公司今年的差旅报销制度里关于海外出差住宿标准的具体规定是什么"}, "at most 30"),
        ({}, "Give a keyword"),
        ({"query": "x", "space_ids": "sp_1", "folder_tokens": "fld_1"}, "not both"),
        ({"query": "x", "scope": "chat"}, "scope must be"),
        ({"query": "x", "sort": "random"}, "sort must be"),
    ],
)
def test_bad_input_is_explained(params, message):
    with pytest.raises(ValueError, match=message):
        build_search_body(params)


def test_thirty_characters_is_accepted():
    assert build_search_body({"query": "公司今年的差旅报销制度里关于海外出差住宿标准的具体规定是什么"})["query"]


def test_result_shape_is_unchanged():
    data = {"res_units": [{"title_highlighted": "<h>Q3</h> plan", "summary_highlighted": "the <h>Q3</h> goals", "entity_type": "WIKI",
                           "result_meta": {"token": "wik1", "url": "https://x/wiki/wik1", "doc_types": "DOCX", "owner_name": "A", "update_time": 1796190000}}],
            "has_more": True, "total": 3, "page_token": "n1"}
    assert to_result(data) == {
        "items": [{"title": "Q3 plan", "summary": "the Q3 goals", "type": "DOCX", "token": "wik1", "url": "https://x/wiki/wik1", "owner": "A", "update_time": 1796190000}],
        "total": 3, "has_more": True, "page_token": "n1",
    }


def test_tool_sends_one_search_request(monkeypatch):
    calls = []

    class FakeClient:
        def _data(self, path, method="post", **kwargs):
            calls.append((path, method, kwargs))
            return {"res_units": [], "has_more": False}

    monkeypatch.setattr(tool_module.FeishuRequest, "for_tool", classmethod(lambda cls, tool: FakeClient()))
    tool = SearchDocumentsTool.__new__(SearchDocumentsTool)
    tool.create_json_message = lambda data: SimpleNamespace(json=data)
    out = list(tool._invoke({"query": "OKR", "scope": "wiki"}))
    assert calls == [(SEARCH_PATH, "post", {"payload": {"query": "OKR", "page_size": 20, "wiki_filter": {}}})]
    assert out[0].json == {"items": [], "total": None, "has_more": False, "page_token": ""}
