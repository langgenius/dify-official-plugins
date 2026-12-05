from unittest.mock import Mock, patch

import pytest
from dify_plugin.entities.datasource import DatasourceRuntime
from dify_plugin.errors.tool import ToolProviderCredentialValidationError
from provider.jina_datasource import JinaProvider

from datasources.jina_datasource import JinaReaderDatasource

READER_URL = "https://r.jina.ai/"
PAGE_URL = "https://example.com/"


@pytest.mark.parametrize("credentials", [{}, {"api_key": ""}, {"api_key": "  "}])
def test_blank_api_key_passes_validation_without_a_network_request(credentials):
    with patch("requests.post") as post:
        JinaProvider().validate_credentials(credentials)
    post.assert_not_called()


@pytest.mark.parametrize("status_code", [200, 401])
def test_supplied_api_key_is_validated(status_code):
    with patch("requests.post", return_value=Mock(status_code=status_code)) as post:
        if status_code == 200:
            JinaProvider().validate_credentials({"api_key": "test-key"})
        else:
            with pytest.raises(ToolProviderCredentialValidationError, match="API key is invalid"):
                JinaProvider().validate_credentials({"api_key": "test-key"})

    assert post.call_args.args == (READER_URL,)
    assert post.call_args.kwargs["headers"]["Authorization"] == "Bearer test-key"


@pytest.mark.parametrize(
    ("credentials", "expected_headers"),
    [
        ({}, {"Accept": "application/json"}),
        ({"api_key": ""}, {"Accept": "application/json"}),
        ({"api_key": "test-key"}, {"Accept": "application/json", "Authorization": "Bearer test-key"}),
    ],
)
def test_single_page_uses_reader(credentials, expected_headers):
    runtime = DatasourceRuntime(credentials=credentials, user_id=None, session_id=None)
    datasource = JinaReaderDatasource(runtime, Mock())
    response = Mock()
    response.json.return_value = {
        "data": {"url": PAGE_URL, "title": "Example", "content": "Example content"}
    }

    with patch("requests.post", return_value=response) as post:
        (message,) = datasource.website_crawl({"url": PAGE_URL, "crawl_sub_pages": False})

    assert post.call_args.args == (READER_URL,)
    assert post.call_args.kwargs["json"] == {"url": PAGE_URL}
    assert post.call_args.kwargs["headers"] == expected_headers
    assert message.result.status == "completed"
    assert message.result.total == message.result.completed == 1
    (page,) = message.result.web_info_list
    assert page.source_url == PAGE_URL
    assert page.content == "Example content"


def test_anonymous_subpage_request_explains_how_to_use_reader():
    runtime = DatasourceRuntime(credentials={}, user_id=None, session_id=None)
    datasource = JinaReaderDatasource(runtime, Mock())

    with (
        patch("requests.post") as post,
        pytest.raises(ValueError, match="Turn off Crawl Subpages"),
    ):
        list(datasource.website_crawl({"url": PAGE_URL, "crawl_sub_pages": True}))

    post.assert_not_called()
