from pathlib import Path
from unittest.mock import Mock, patch

import pytest
import requests
from dify_plugin import DifyPluginEnv
from dify_plugin.core.plugin_registration import PluginRegistration
from dify_plugin.entities.datasource import DatasourceRuntime
from dify_plugin.errors.tool import ToolProviderCredentialValidationError
from provider.jina_datasource import JinaProvider

from datasources.jina_datasource import JinaReaderDatasource

READER_URL = "https://r.jina.ai/"
PAGE_URL = "https://example.com/article?lang=en"


def test_datasource_configuration_exposes_only_url_and_optional_key(monkeypatch):
    monkeypatch.chdir(Path(__file__).resolve().parents[1])
    (provider,) = PluginRegistration(DifyPluginEnv()).datasource_configuration
    assert provider.identity.name == "jinareader"
    assert provider.provider_type == "website_crawl"
    (api_key,) = provider.credentials_schema
    assert api_key.name == "api_key"
    assert not api_key.required
    (datasource,) = provider.datasources
    assert datasource.identity.name == "jina_reader"
    (url,) = datasource.parameters
    assert url.name == "url"
    assert url.required
    assert url.type == "string"


@pytest.mark.parametrize("credentials", [{}, {"api_key": ""}, {"api_key": "  "}])
def test_blank_api_key_passes_validation_without_a_network_request(credentials):
    with patch("requests.Session.request") as request:
        JinaProvider().validate_credentials(credentials)
    request.assert_not_called()


@pytest.mark.parametrize(
    ("status_code", "expected_error"),
    [
        (200, None),
        (401, "API key is invalid"),
        (403, "API key is invalid"),
        (402, "insufficient balance"),
        (429, "rate limit exceeded"),
        (503, r"Could not validate the Jina API key \(HTTP 503\)"),
    ],
)
def test_supplied_api_key_is_validated(status_code, expected_error):
    with patch("requests.Session.request", return_value=Mock(status_code=status_code)) as request:
        if expected_error is None:
            JinaProvider().validate_credentials({"api_key": "  test-key  "})
        else:
            with pytest.raises(ToolProviderCredentialValidationError, match=expected_error):
                JinaProvider().validate_credentials({"api_key": "  test-key  "})

    request.assert_called_once()
    assert request.call_args.kwargs["method"] == "post"
    assert request.call_args.kwargs["url"] == READER_URL
    assert request.call_args.kwargs["headers"]["Authorization"] == "Bearer test-key"
    assert request.call_args.kwargs["timeout"] == 30


def test_supplied_api_key_network_error_is_reported():
    with (
        patch("requests.Session.request", side_effect=requests.Timeout()),
        pytest.raises(
            ToolProviderCredentialValidationError, match="Could not validate the Jina API key"
        ),
    ):
        JinaProvider().validate_credentials({"api_key": "test-key"})


@pytest.mark.parametrize(
    "parameters",
    [
        {"url": PAGE_URL},
        {"url": f"  {PAGE_URL}  "},
        {"url": PAGE_URL, "crawl_sub_pages": False},
        {"url": PAGE_URL, "crawl_sub_pages": True, "limit": 10, "use_sitemap": True},
    ],
)
@pytest.mark.parametrize(
    ("credentials", "expected_headers"),
    [
        ({}, {"Accept": "application/json"}),
        ({"api_key": ""}, {"Accept": "application/json"}),
        ({"api_key": "  "}, {"Accept": "application/json"}),
        (
            {"api_key": "  test-key  "},
            {"Accept": "application/json", "Authorization": "Bearer test-key"},
        ),
    ],
)
def test_single_page_uses_reader(credentials, expected_headers, parameters):
    runtime = DatasourceRuntime(credentials=credentials, user_id=None, session_id=None)
    datasource = JinaReaderDatasource(runtime, Mock())
    response = Mock()
    response.json.return_value = {
        "data": {
            "url": PAGE_URL,
            "title": "Example",
            "description": "Example description",
            "content": "Example content",
        }
    }

    with patch("requests.Session.request", return_value=response) as request:
        (message,) = datasource.website_crawl(parameters)

    request.assert_called_once()
    assert request.call_args.kwargs["method"] == "get"
    assert request.call_args.kwargs["url"] == READER_URL + PAGE_URL
    assert request.call_args.kwargs["headers"] == expected_headers
    assert request.call_args.kwargs["timeout"] == (10, 60)
    response.raise_for_status.assert_called_once_with()
    assert message.result.status == "completed"
    assert message.result.total == message.result.completed == 1
    (page,) = message.result.web_info_list
    assert page.source_url == PAGE_URL
    assert page.title == "Example"
    assert page.description == "Example description"
    assert page.content == "Example content"


@pytest.mark.parametrize(
    ("parameters", "expected_error"),
    [
        ({}, "URL is required"),
        ({"url": None}, "URL is required"),
        ({"url": ""}, "URL is required"),
        ({"url": "   "}, "URL is required"),
        ({"url": "/relative/path"}, "valid http or https URL"),
        ({"url": "ftp://example.com/file"}, "valid http or https URL"),
        ({"url": "https://"}, "valid http or https URL"),
    ],
)
def test_invalid_url_is_rejected_without_network_request(parameters, expected_error):
    runtime = DatasourceRuntime(credentials={}, user_id=None, session_id=None)
    datasource = JinaReaderDatasource(runtime, Mock())

    with (
        patch("requests.Session.request") as request,
        pytest.raises(ValueError, match=expected_error),
    ):
        list(datasource.website_crawl(parameters))

    request.assert_not_called()


@pytest.mark.parametrize(
    ("data", "expected_content"),
    [
        ({"content": "Example content"}, "Example content"),
        ({"content": None}, ""),
        ({}, ""),
    ],
)
def test_reader_result_falls_back_to_requested_url_and_empty_metadata(data, expected_content):
    runtime = DatasourceRuntime(credentials={}, user_id=None, session_id=None)
    datasource = JinaReaderDatasource(runtime, Mock())
    response = Mock()
    response.json.return_value = {"data": data}

    with patch("requests.Session.request", return_value=response):
        (message,) = datasource.website_crawl({"url": f"  {PAGE_URL}  "})

    (page,) = message.result.web_info_list
    assert page.source_url == PAGE_URL
    assert page.title == page.description == ""
    assert page.content == expected_content


@pytest.mark.parametrize(
    ("payload", "expected_error"),
    [
        ({}, "Unexpected response format from Jina Reader"),
        ({"data": None}, "Unexpected response format from Jina Reader"),
        ({"data": {"content": ["not", "a", "string"]}}, "Unexpected content format from Jina Reader"),
    ],
)
def test_malformed_reader_payload_is_reported(payload, expected_error):
    runtime = DatasourceRuntime(credentials={}, user_id=None, session_id=None)
    datasource = JinaReaderDatasource(runtime, Mock())
    response = Mock()
    response.json.return_value = payload

    with (
        patch("requests.Session.request", return_value=response),
        pytest.raises(ValueError, match=expected_error),
    ):
        list(datasource.website_crawl({"url": PAGE_URL}))


def test_reader_http_error_is_reported():
    runtime = DatasourceRuntime(credentials={}, user_id=None, session_id=None)
    datasource = JinaReaderDatasource(runtime, Mock())
    response = Mock()
    response.raise_for_status.side_effect = requests.HTTPError("Reader unavailable")

    with (
        patch("requests.Session.request", return_value=response),
        pytest.raises(ValueError, match="An error occurred: Reader unavailable"),
    ):
        list(datasource.website_crawl({"url": PAGE_URL}))
