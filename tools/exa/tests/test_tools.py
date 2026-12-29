from contextlib import chdir
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest
import yaml
from dify_plugin import DifyPluginEnv
from dify_plugin.core.plugin_registration import PluginRegistration
from dify_plugin.errors.tool import ToolProviderCredentialValidationError
from tools._client import ExaError
from tools.exa_answer import MODELS
from tools.exa_search import CATEGORIES, SEARCH_TYPES

ROOT = Path(__file__).resolve().parents[1]
KEY = {"exa_api_key": "offline-key"}
PAGE = {
    "title": "Guide",
    "url": "https://example.org",
    "publishedDate": "2026-01-01",
    "highlights": ["Key point"],
    "text": "Full article",
    "summary": "Short version",
}


@pytest.fixture(scope="session")
def plugin():
    with chdir(ROOT):
        return PluginRegistration(DifyPluginEnv())


@pytest.fixture(autouse=True)
def request_mock():
    with patch("tools._client.httpx.post", return_value=httpx.Response(200, json={"results": []})) as mock:
        yield mock


@pytest.fixture
def invoke(plugin):
    def run(name, **params):
        tool = plugin.tools_mapping["exa"][2]["exa_" + name][1].from_credentials(KEY)
        structured, markdown = tool.invoke(params)
        return structured.message.json_object, markdown.message.text

    return run


def check_request(mock, path, payload):
    mock.assert_called_once_with(
        "https://api.exa.ai/" + path,
        headers={
            "x-api-key": "offline-key",
            "x-exa-integration": "dify-official-plugin",
            "Accept": "application/json",
            "Content-Type": "application/json",
        },
        json=payload,
        timeout=110,
    )


def test_provider(plugin, request_mock):
    plugin.get_tool_provider_cls("exa")().validate_credentials(KEY)
    check_request(request_mock, "search", {"query": "test", "type": "auto", "numResults": 1})


@pytest.mark.parametrize("status", [401, 403])
def test_bad_key(plugin, request_mock, status):
    request_mock.return_value = httpx.Response(status, json={"error": "offline-key"})
    with pytest.raises(ToolProviderCredentialValidationError, match=str(status)) as error:
        plugin.get_tool_provider_cls("exa")().validate_credentials(KEY)
    assert "offline-key" not in str(error.value)


@pytest.mark.parametrize("credentials", [{}, {"exa_api_key": "  "}])
def test_missing_key(plugin, request_mock, credentials):
    with pytest.raises(ToolProviderCredentialValidationError, match="API key"):
        plugin.get_tool_provider_cls("exa")().validate_credentials(credentials)
    request_mock.assert_not_called()


def test_search(invoke, request_mock):
    response = {"results": [PAGE], "requestId": "abc"}
    request_mock.return_value = httpx.Response(200, json=response)
    data, text = invoke(
        "search", query="energy", search_type="deep", num_results=4, category="news",
        include_domains=" a.org, b.org, ", exclude_domains="spam.org",
        start_published_date="2025-01-01", end_published_date="2026-01-01",
        user_location="us", moderation=True, text=True, summary=True, max_age_hours=0,
        useAutoprompt=True, includeText="x", excludeText="y", livecrawl="always",
        startCrawlDate="2020-01-01", endCrawlDate="2025-01-01",
    )
    check_request(request_mock, "search", {
        "query": "energy", "type": "deep", "numResults": 4, "category": "news",
        "includeDomains": ["a.org", "b.org"], "excludeDomains": ["spam.org"],
        "startPublishedDate": "2025-01-01", "endPublishedDate": "2026-01-01",
        "userLocation": "US", "moderation": True,
        "contents": {"text": True, "highlights": True, "summary": {}, "maxAgeHours": 0},
    })
    assert data == response
    for phrase in ("[Guide](https://example.org)", "Key point", "Short version", "Full article"):
        assert phrase in text


def test_search_defaults(invoke, request_mock):
    assert invoke("search", query="guide")[1] == "No results found."
    check_request(request_mock, "search", {
        "query": "guide", "type": "auto", "numResults": 10, "moderation": False,
        "contents": {"highlights": True, "text": False},
    })


@pytest.mark.parametrize("params,field", [
    ({"category": "people", "exclude_domains": "x.org"}, "exclude_domains"),
    ({"category": "company", "start_published_date": "2026-01-01"}, "start_published_date"),
    ({"category": "people", "end_published_date": "2026-01-01"}, "end_published_date"),
    ({"search_type": "lite", "max_age_hours": -1}, "lite"),
    ({"search_type": "lite", "summary": True}, "lite"),
    ({"search_type": "unsupported"}, "search_type"),
    ({"category": "unsupported"}, "category"),
    ({"num_results": 101}, "num_results"),
    ({"num_results": 1.5}, "num_results"),
    ({"max_age_hours": -2}, "max_age_hours"),
    ({"user_location": "USA"}, "user_location"),
])
def test_invalid_search(invoke, request_mock, params, field):
    with pytest.raises(ValueError, match=field):
        invoke("search", query="guide", **params)
    request_mock.assert_not_called()


def test_contents(invoke, request_mock):
    urls = ["https://a.org", "https://b.org", "https://c.org"]
    response = {
        "results": [{**PAGE, "subpages": [{"title": "Team", "url": "https://a.org/team"}]}],
        "statuses": [{"id": urls[1], "status": "error", "error": {"tag": "NOT_FOUND"}}],
    }
    request_mock.return_value = httpx.Response(200, json=response)
    data, text = invoke(
        "contents", urls=" https://a.org, https://b.org,\r\nhttps://c.org\n",
        max_age_hours=-1, subpages=2, subpage_target="team, careers", livecrawl_timeout=90000,
        summary=True, livecrawl="never", crawledBeforeDate="2020-01-01",
    )
    check_request(request_mock, "contents", {
        "urls": urls, "text": True, "highlights": True, "summary": {}, "maxAgeHours": -1,
        "subpages": 2, "subpageTarget": ["team", "careers"], "livecrawlTimeout": 90000,
    })
    assert data == response
    assert "Team" in text and "NOT_FOUND" in text and urls[1] in text


def test_contents_options(invoke, request_mock):
    invoke("contents", urls=PAGE["url"], text=False, highlights=False, subpage_target="jobs")
    check_request(request_mock, "contents", {
        "urls": [PAGE["url"]], "text": False, "highlights": False, "subpageTarget": "jobs",
    })


@pytest.mark.parametrize("params", [
    {"urls": ",\n "}, {"max_age_hours": 721}, {"livecrawl_timeout": 0},
    {"livecrawl_timeout": 90001}, {"subpages": -1},
])
def test_invalid_contents(invoke, request_mock, params):
    with pytest.raises(ValueError):
        invoke("contents", **{"urls": PAGE["url"], **params})
    request_mock.assert_not_called()


def test_answer(invoke, request_mock):
    response = {"answer": "Paris [1]", "citations": [PAGE]}
    request_mock.return_value = httpx.Response(200, json=response)
    data, text = invoke(
        "answer", query="Capital of France?", model="exa-pro", text=True,
        system_prompt="Be brief", user_location="FR", stream=True,
    )
    check_request(request_mock, "answer", {
        "query": "Capital of France?", "model": "exa-pro", "text": True,
        "systemPrompt": "Be brief", "userLocation": "FR", "stream": False,
    })
    assert data == response
    assert text.startswith("Paris [1]") and "## Citations" in text
    assert "[Guide](https://example.org)" in text and "Full article" in text


def test_answer_defaults(invoke, request_mock):
    request_mock.return_value = httpx.Response(200, json={"answer": "Paris", "citations": []})
    assert invoke("answer", query="Capital?")[1] == "Paris"
    check_request(request_mock, "answer", {
        "query": "Capital?", "model": "exa", "text": False, "stream": False,
    })


@pytest.mark.parametrize("tool,params", [
    ("search", {"query": "example"}), ("answer", {"query": "example"}),
    ("contents", {"urls": PAGE["url"]}),
])
@pytest.mark.parametrize("status", [400, 429, 503])
def test_http_error(invoke, request_mock, tool, params, status):
    request_mock.return_value = httpx.Response(status, json={"error": "Failed offline-key"})
    with pytest.raises(ExaError, match=f"{status}.*Failed") as exc:
        invoke(tool, **params)
    assert "offline-key" not in str(exc.value)


@pytest.mark.parametrize("error", [httpx.ReadTimeout("timeout"), httpx.ConnectError("unreachable")])
def test_network_error(invoke, request_mock, error):
    request_mock.side_effect = error
    with pytest.raises(ExaError, match="timed out|network error"):
        invoke("search", query="example")


def test_invalid_response(invoke, request_mock):
    request_mock.return_value = httpx.Response(200, text="not JSON")
    with pytest.raises(ExaError, match="invalid JSON"):
        invoke("answer", query="example")


def test_manifest_and_tools():
    manifest = yaml.safe_load((ROOT / "manifest.yaml").read_text())
    assert manifest["author"] == "langgenius"
    assert manifest["plugins"]["tools"] == ["provider/exa.yaml"]
    assert manifest["icon"] == "exa.jpg"
    assert (ROOT / "_assets" / manifest["icon"]).read_bytes().startswith(b"\xff\xd8\xff")
    provider = yaml.safe_load((ROOT / "provider/exa.yaml").read_text())
    assert provider["identity"]["author"] == "langgenius"
    assert provider["tools"] == [f"tools/exa_{name}.yaml" for name in ("search", "contents", "answer")]
    options = {}
    for path in provider["tools"]:
        config = yaml.safe_load((ROOT / path).read_text())
        assert config["identity"]["name"] == Path(path).stem
        assert config["identity"]["author"] == "langgenius"
        assert (ROOT / config["extra"]["python"]["source"]).is_file()
        for param in config["parameters"]:
            assert param["form"] == ("llm" if param["required"] else "form")
            if param["type"] == "select":
                options[param["name"]] = [item["value"] for item in param["options"]]
    assert options == {
        "search_type": ["auto", "fast", "instant", "lite", "deep-lite", "deep", "deep-reasoning"],
        "category": ["company", "publication", "news", "personal site", "financial report", "people"],
        "model": ["exa", "exa-pro", "exa-research", "exa-fast"],
    }
    assert list(SEARCH_TYPES) == options["search_type"]
    assert list(CATEGORIES) == options["category"]
    assert list(MODELS) == options["model"]
