from unittest.mock import Mock, patch

import pytest
import requests
from dify_plugin.errors.model import CredentialsValidateFailedError

from models._credentials import DEFAULT_ENDPOINT_URL, normalize_endpoint_url, validate_model_access


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, DEFAULT_ENDPOINT_URL),
        ("", DEFAULT_ENDPOINT_URL),
        ("  ", DEFAULT_ENDPOINT_URL),
        ("https://api.lazu.ai/v1/", "https://api.lazu.ai/v1"),
        ("http://localhost:3001", "http://localhost:3001/v1"),
        ("http://localhost:3001/v1/", "http://localhost:3001/v1"),
        ("https://gateway.example.com/proxy/v1/", "https://gateway.example.com/proxy/v1"),
    ],
)
def test_normalize_endpoint_url(raw, expected: str) -> None:
    assert normalize_endpoint_url(raw) == expected


@pytest.mark.parametrize("raw", ["ftp://api.lazu.ai/v1", "not-a-url", "https://u:p@api.lazu.ai/v1"])
def test_normalize_endpoint_url_rejects_invalid(raw: str) -> None:
    with pytest.raises(CredentialsValidateFailedError):
        normalize_endpoint_url(raw)


def test_validate_requires_api_key() -> None:
    with pytest.raises(CredentialsValidateFailedError, match="API key is required"):
        validate_model_access({})


def test_validate_accepts_valid_key_and_model() -> None:
    resp = Mock(status_code=200)
    resp.json.return_value = {"data": [{"id": "deepseek-flash"}, {"id": "claude-sonnet-5-5"}]}

    with patch("models._credentials.requests.get", return_value=resp) as get:
        validate_model_access({"api_key": "test-placeholder-token"}, model="deepseek-flash")

    get.assert_called_once()
    assert get.call_args.args[0] == "https://api.lazu.ai/v1/models"
    assert get.call_args.kwargs["headers"]["Authorization"] == "Bearer test-placeholder-token"


def test_validate_rejects_401() -> None:
    resp = Mock(status_code=401)
    with patch("models._credentials.requests.get", return_value=resp):
        with pytest.raises(CredentialsValidateFailedError, match="Invalid Lazu API key"):
            validate_model_access({"api_key": "test-placeholder-token"})


def test_validate_rejects_missing_model() -> None:
    resp = Mock(status_code=200)
    resp.json.return_value = {"data": [{"id": "deepseek-flash"}]}
    with patch("models._credentials.requests.get", return_value=resp):
        with pytest.raises(CredentialsValidateFailedError, match="not available"):
            validate_model_access({"api_key": "test-placeholder-token"}, model="unknown-model")


def test_validate_handles_network_error() -> None:
    with patch(
        "models._credentials.requests.get",
        side_effect=requests.ConnectionError("connection refused"),
    ):
        with pytest.raises(CredentialsValidateFailedError, match="Unable to reach"):
            validate_model_access({"api_key": "test-placeholder-token"})
