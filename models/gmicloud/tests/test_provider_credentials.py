"""Offline checks for provider credential validation. No request leaves the process."""

from unittest import mock

import pytest

from provider.gmicloud import GmicloudModelProvider


@pytest.mark.parametrize(
    "base_url",
    [
        "https://api.gmi-serving.com",
        "https://api.gmi-serving.com/",
        "https://api.gmi-serving.com/v1",
        "https://api.gmi-serving.com/v1/",
    ],
)
def test_validation_requests_models_under_a_single_v1(base_url):
    credentials = {"gmicloud_api_key": "test", "endpoint_url": base_url}

    with mock.patch("provider.gmicloud.requests.get") as get:
        get.return_value.status_code = 200
        GmicloudModelProvider.validate_provider_credentials(None, credentials)

    assert get.call_args.args[0] == "https://api.gmi-serving.com/v1/models"
    assert credentials["endpoint_url"] == base_url


def test_validation_defaults_to_the_public_endpoint():
    with mock.patch("provider.gmicloud.requests.get") as get:
        get.return_value.status_code = 200
        GmicloudModelProvider.validate_provider_credentials(None, {"gmicloud_api_key": "test"})

    assert get.call_args.args[0] == "https://api.gmi-serving.com/v1/models"
