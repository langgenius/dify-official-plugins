import os

import pytest
from dify_plugin.errors.tool import ToolProviderCredentialValidationError


@pytest.fixture(params=["anonymous", "authenticated"])
def live(request, pytestconfig, invoke):
    mode = request.param
    if pytestconfig.getoption("--live") not in {mode, "all"}:
        pytest.skip(f"Use --live={mode} to call AnySearch")
    credentials = {}
    if mode == "authenticated":
        credentials["api_key"] = os.environ["ANYSEARCH_API_KEY"]

    def call(name, **parameters):
        data, _ = invoke(name, parameters, credentials)
        assert data["request_id"]
        return data

    return call


def test_search(live):
    data = live(
        "search", query="pytest official documentation", max_results=1, output_format="markdown"
    )
    assert len(data["results"]) == data["result_count"] == 1
    assert data["results"][0]["url"].startswith(("http://", "https://"))
    assert data["results"][0]["content"]
    assert data["metadata"]["search_time_ms"] >= 0


def test_discover_and_search(live):
    index = live("discover")
    counts = {item["domain"]: item["sub_domain_count"] for item in index["domains"]}
    directory = live("discover", domains="code,general")
    assert {item["domain"]: item["sub_domain_count"] for item in directory["domains"]} == {
        "code": counts["code"],
        "general": counts["general"],
    }
    tags = {source["tag"]: source for source in directory["capabilities"]}
    source = tags["code.doc"]
    assert any(param["name"] == "library" for param in source["parameters"])
    data = live(
        "vertical_search",
        query="React useEffect cleanup",
        tag=source["tag"],
        params_json='{"library":"react"}',
        max_results=1,
    )
    assert data["tag"] == source["tag"]
    assert len(data["results"]) == 1


def test_extract(live):
    url = "https://www.w3.org/WAI/ER/tests/xhtml/testfiles/resources/pdf/dummy.pdf"
    data = live("extract", url=url)
    assert data["url"] == url
    assert "Dummy PDF file" in data["content"]


def test_validate_credentials(pytestconfig, provider):
    if pytestconfig.getoption("--live") not in {"authenticated", "all"}:
        pytest.skip("Use --live=authenticated to validate provider credentials")
    provider.validate_credentials({"api_key": os.environ["ANYSEARCH_API_KEY"]})
    with pytest.raises(ToolProviderCredentialValidationError, match="401"):
        provider.validate_credentials({"api_key": "invalid-anysearch-plugin-test-key"})
