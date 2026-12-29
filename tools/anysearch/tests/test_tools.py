import json

import httpx
import pytest
from dify_plugin.errors.tool import ToolProviderCredentialValidationError
from pydantic import ValidationError

from tools import _client
from tools._client import AnySearchError


@pytest.fixture(autouse=True)
def server(httpserver_ipv4, monkeypatch):
    monkeypatch.setattr(_client, "API_URL", httpserver_ipv4.url_for("/v1"))
    yield httpserver_ipv4
    httpserver_ipv4.check()


def success(data):
    return {"code": 0, "message": "success", "data": data, "request_id": "req-123"}


def search_data(*results):
    return {
        "results": list(results),
        "metadata": {"total_results": len(results), "search_time_ms": 17},
    }


def test_credentials(provider, server):
    provider.validate_credentials({})
    provider.validate_credentials({"api_key": "  "})
    assert not server.log
    server.expect_oneshot_request(
        "/v1/domains", method="GET", headers={"Authorization": "Bearer local-key"}
    ).respond_with_json(success({"domains": []}))
    provider.validate_credentials({"api_key": " local-key "})
    assert server.log[0][0].data == b""


def test_invalid_credentials(provider, server):
    server.expect_oneshot_request("/v1/domains", method="GET").respond_with_json(
        {"code": -1, "error_code": "invalid_api_key", "message": "bad-key"}, status=401
    )
    with pytest.raises(ToolProviderCredentialValidationError, match="invalid_api_key") as error:
        provider.validate_credentials({"api_key": "bad-key"})
    assert "bad-key" not in str(error.value)


@pytest.mark.parametrize("key", ["secret\n", "header\r\nvalue", "a b", "密钥", 123])
def test_invalid_key_format(provider, server, key):
    with pytest.raises(ToolProviderCredentialValidationError):
        provider.validate_credentials({"api_key": key})
    assert not server.log


def test_anonymous_search(invoke, server):
    result = {
        "title": "pytest documentation",
        "url": "https://docs.pytest.org/",
        "snippet": "Start with pytest",
        "content": None,
        "published_at": "2 days ago",
        "metadata": {"source": "docs"},
    }
    server.expect_oneshot_request(
        "/v1/search",
        method="POST",
        json={"query": "pytest 文档", "max_results": 5, "format": "json"},
    ).respond_with_json(success(search_data(result)))
    data, text = invoke("search", {"query": "  pytest 文档 ", "zone": "auto", "language": ""})
    assert "Authorization" not in server.log[0][0].headers
    assert data["results"] == [{**result, "content": result["snippet"]}]
    assert data["metadata"]["search_time_ms"] == 17
    assert data["request_id"] == "req-123"
    assert data["result_count"] == 1
    assert result["url"] in text and result["snippet"] in text


def test_empty_search(invoke, server):
    server.expect_oneshot_request("/v1/search", method="POST").respond_with_json(
        success(search_data())
    )
    data, text = invoke("search", {"query": "no results"})
    assert data["results"] == [] and data["result_count"] == 0
    assert "No results" in text


def test_vertical_search_preserves_json_types_and_new_tags(invoke, server):
    params = {"precision": True, "filters": [None, 3, {"code": "  indented\n"}]}
    result = {"title": "", "url": "https://example.com/doc", "content": "## pytest", "metadata": ""}
    server.expect_oneshot_request(
        "/v1/search",
        method="POST",
        headers={"Authorization": "Bearer local-key"},
        json={
            "query": "pytest",
            "tag": "new_source.docs",
            "params": params,
            "max_results": 1,
            "zone": "intl",
            "language": "zh-CN",
            "format": "markdown",
        },
    ).respond_with_json(success(search_data(result)))
    data, text = invoke(
        "vertical_search",
        {
            "query": "pytest",
            "tag": "new_source.docs",
            "params_json": json.dumps(params),
            "max_results": 1.0,
            "zone": "intl",
            "language": "zh-CN",
            "output_format": "markdown",
        },
        {"api_key": "local-key"},
    )
    assert data["tag"] == "new_source.docs"
    assert data["results"] == [result]
    assert "## pytest" in text


def test_discovery_to_vertical_search(invoke, server):
    summary = {"domain": "code", "description": "Developer docs"}
    docs = {
        "sub_domain": "code.doc",
        "description": "Documentation",
        "params": {"library": {"required": False, "description": "Library name", "sort_order": 0}},
    }
    server.expect_ordered_request("/v1/domains", method="GET").respond_with_json(
        success({"domains": [{**summary, "sub_domain_count": 1}], "topology_version": 18})
    )
    server.expect_ordered_request(
        "/v1/sub-domains", method="GET", query_string="domain=code&domain=general"
    ).respond_with_json(success({"domains": [{**summary, "sub_domains": [docs]}]}))
    server.expect_ordered_request(
        "/v1/search",
        method="POST",
        json={"query": "useEffect", "tag": "code.doc", "max_results": 5, "format": "json"},
    ).respond_with_json(success(search_data()))

    index, _ = invoke("discover", {})
    assert index["domains"][0]["sub_domain_count"] == 1
    assert index["metadata"]["topology_version"] == 18
    assert index["capabilities"] == []
    directory, text = invoke("discover", {"domains": "code, general"})
    source = directory["capabilities"][0]
    assert source["tag"] == "code.doc"
    assert source["parameters"][0]["name"] == "library"
    assert source["parameters"][0]["required"] is False
    assert "code.doc" in text and "Library name" in text
    invoke("vertical_search", {"query": "useEffect", "tag": source["tag"]})


@pytest.mark.parametrize(
    "url, limit, expected",
    [("https://example.org/docs?q=中文", 3, "正文🍎"), ("https://1.1.1.1/", 5, "正文🍎结束")],
)
def test_extract(invoke, server, url, limit, expected):
    server.expect_oneshot_request(
        "/v1/extract", method="POST", json={"url": url}
    ).respond_with_json(success({"url": url, "title": "", "content": "正文🍎结束"}))
    data, text = invoke("extract", {"url": url + "#section", "max_chars": limit})
    assert data["content"] == text == expected
    assert data["truncated"] is (limit < 5)
    assert data["received_length"] == 5 and data["content_length"] == len(expected)


@pytest.mark.parametrize(
    "name, parameters",
    [
        ("search", {"query": "  "}),
        ("search", {"query": "x", "max_results": 0}),
        ("search", {"query": "x", "max_results": 11}),
        ("search", {"query": "x", "max_results": 1.5}),
        ("search", {"query": "x", "max_results": True}),
        ("search", {"query": "x", "zone": "unknown"}),
        ("search", {"query": "x", "output_format": "xml"}),
        ("search", {"query": "x", "tag": "code.doc"}),
        ("discover", {"domains": "code,,general"}),
        ("discover", {"domains": "code&domain=general"}),
        ("discover", {"domains": ["code"]}),
        ("vertical_search", {"tag": "code.doc", "query": ""}),
        ("vertical_search", {"query": "x", "tag": "code"}),
        ("vertical_search", {"query": "x"}),
        ("extract", {"url": "https://example.org", "max_chars": 50001}),
        ("extract", {"url": "https://example.org", "max_chars": False}),
        ("extract", {"url": "https://example.org/" + "字" * 5500}),
    ],
)
def test_invalid_input(invoke, server, name, parameters):
    with pytest.raises(ValidationError):
        invoke(name, parameters)
    assert not server.log


@pytest.mark.parametrize(
    "value",
    [
        "[1, 2]",
        "invalid",
        "null",
        '{"p": 1, "p": 2}',
        '{"p": [NaN]}',
        '{"p": 1e999}',
        json.dumps({"key": "a" * 16384}),
    ],
)
def test_invalid_params_json(invoke, server, value):
    with pytest.raises(ValidationError, match="params_json"):
        invoke("vertical_search", {"tag": "code.doc", "query": "x", "params_json": value})
    assert not server.log


@pytest.mark.parametrize(
    "url",
    [
        "file:///test",
        "ftp://example.com/",
        "https:///missing",
        "http://user:secret@example.org",
        "http://localhost/",
        "https://printer.local/",
        "http://192.168.1.1",
        "http://127.1/",
        "http://0x7f000001/",
        "http://[::1]/",
        "http://[::ffff:127.0.0.1]/",
        "https://example.com/has space",
        "https://example.com:99999/",
    ],
)
def test_invalid_extract_url(invoke, server, url):
    with pytest.raises(ValidationError) as error:
        invoke("extract", {"url": url})
    assert "secret" not in str(error.value)
    assert not server.log


@pytest.mark.parametrize(
    "status, expected",
    [(200, "code -1"), (400, "parameters"), (402, "quota"), (429, "rate limit"), (503, "HTTP 503")],
)
def test_api_errors_never_echo_body_or_retry(invoke, server, status, expected):
    server.expect_oneshot_request("/v1/search", method="POST").respond_with_json(
        {
            "code": -1,
            "error_code": "local-key",
            "message": "password=secret",
            "data": {"request_id": "nested-id"},
        },
        status=status,
    )
    with pytest.raises(AnySearchError, match=expected) as error:
        invoke("search", {"query": "x"}, {"api_key": "local-key"})
    assert "nested-id" in str(error.value)
    assert "secret" not in str(error.value) and "local-key" not in str(error.value)
    assert len(server.log) == 1


def test_request_id_header_fallback(invoke, server):
    server.expect_oneshot_request("/v1/search", method="POST").respond_with_json(
        {"code": 0, "data": search_data()}, headers={"X-Request-ID": "proxy-id, request-id"}
    )
    data, _ = invoke("search", {"query": "x"})
    assert data["request_id"] == "request-id"


@pytest.mark.parametrize(
    "body",
    [
        "secret",
        "[]",
        "{}",
        '{"code": false, "data": {}}',
        '{"code": 0, "code": 1}',
        json.dumps(success({"results": None})),
        json.dumps(success(search_data({"title": "secret", "url": "bad"}))),
    ],
)
def test_malformed_responses(invoke, server, body):
    server.expect_oneshot_request("/v1/search", method="POST").respond_with_data(body)
    with pytest.raises(AnySearchError) as error:
        invoke("search", {"query": "x"})
    assert "secret" not in str(error.value)


def test_non_json_http_error(invoke, server):
    server.expect_oneshot_request("/v1/extract", method="POST").respond_with_data(
        "secret", status=502
    )
    with pytest.raises(AnySearchError, match="HTTP 502") as error:
        invoke("extract", {"url": "https://example.org/"})
    assert "secret" not in str(error.value)


def test_redirect_is_not_followed(invoke, server):
    server.expect_oneshot_request("/v1/domains", method="GET").respond_with_data(
        "", status=307, headers={"Location": "/unexpected"}
    )
    with pytest.raises(AnySearchError, match="HTTP 307"):
        invoke("discover", {}, {"api_key": "local-key"})
    assert len(server.log) == 1


def test_oversized_response(invoke, server):
    server.expect_oneshot_request("/v1/domains", method="GET").respond_with_data(
        b"x" * (2 * 1024 * 1024 + 1)
    )
    with pytest.raises(AnySearchError, match="2 MiB"):
        invoke("discover", {})


@pytest.mark.parametrize("error", [httpx.ReadTimeout, httpx.ConnectError])
def test_transport_errors(invoke, monkeypatch, error):
    def fail(*args, **kwargs):
        raise error("secret")

    monkeypatch.setattr(httpx, "stream", fail)
    with pytest.raises(AnySearchError) as caught:
        invoke("search", {"query": "x"})
    assert "secret" not in str(caught.value)
