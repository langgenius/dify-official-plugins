"""GitHub App and access token credentials, as the tools and the provider resolve them."""

import time
from types import SimpleNamespace
from unittest.mock import patch

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from dify_plugin.errors.model import InvokeError
from dify_plugin.errors.tool import ToolProviderCredentialValidationError
from provider.github import GithubProvider
from tools import github_auth
from tools.github_auth import resolve_access_token

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
PEM = KEY.private_bytes(
    serialization.Encoding.PEM,
    serialization.PrivateFormat.TraditionalOpenSSL,  # what GitHub hands out
    serialization.NoEncryption(),
).decode()
APP = {"app_id": "123", "app_installation_id": "456", "app_private_key": PEM}


@pytest.fixture(autouse=True)
def _empty_cache():
    github_auth._installation_tokens.clear()


def minted(token="ghs_1", lasts=3600, status=201):
    expires_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + lasts))
    body = {"token": token, "expires_at": expires_at} if status == 201 else {"message": "Bad credentials"}
    return SimpleNamespace(status_code=status, json=lambda: body)


def test_access_token_is_used_as_is():
    assert resolve_access_token({"access_tokens": " ghp_x "}) == "ghp_x"
    # What Dify sends when the App fields are left empty.
    assert resolve_access_token({"access_tokens": "ghp_x", "app_id": "", "app_private_key": None}) == "ghp_x"


@pytest.mark.parametrize(
    ("credentials", "message"),
    [
        ({}, "credentials are required"),
        ({"access_tokens": "  "}, "credentials are required"),
        ({**APP, "access_tokens": "ghp_x"}, "not both"),
        ({"app_id": "123"}, "missing: app_installation_id, app_private_key"),
        ({**APP, "app_installation_id": "../app"}, "must be a number"),
        ({**APP, "app_private_key": "nonsense"}, "not a valid RSA private key"),
        ({**APP, "app_private_key": "-----BEGIN X-----\nAAAA\n-----END X-----"}, "not a valid RSA private key"),
    ],
)
def test_unusable_credentials_are_refused_before_any_request(credentials, message):
    with patch.object(github_auth.requests, "post") as post, pytest.raises(InvokeError, match=message):
        resolve_access_token(credentials)
    post.assert_not_called()


@pytest.mark.parametrize(
    "pasted",
    [PEM, PEM.replace("\n", ""), PEM.replace("\n", " "), PEM.replace("\n", "\\n"), PEM.replace("\n", "\r\n")],
    ids=["file", "line breaks dropped", "spaces", "escaped", "crlf"],
)
def test_app_mints_an_installation_token_however_the_key_was_pasted(pasted):
    with patch.object(github_auth.requests, "post", return_value=minted()) as post:
        assert resolve_access_token({**APP, "app_private_key": pasted}) == "ghs_1"

    assert post.call_args.args == ("https://api.github.com/app/installations/456/access_tokens",)
    token = post.call_args.kwargs["headers"]["Authorization"].removeprefix("Bearer ")
    claims = jwt.decode(token, KEY.public_key(), algorithms=["RS256"])
    assert claims["iss"] == "123"
    assert claims["exp"] - claims["iat"] <= 600


def test_installation_token_is_reused_until_it_is_about_to_expire():
    with patch.object(github_auth.requests, "post", side_effect=[minted("a"), minted("b", lasts=60), minted("c")]):
        assert [resolve_access_token(APP), resolve_access_token(APP)] == ["a", "a"]
        other = {**APP, "app_installation_id": "789"}
        assert [resolve_access_token(other), resolve_access_token(other)] == ["b", "c"]


def test_github_refusing_the_app_says_why():
    with patch.object(github_auth.requests, "post", return_value=minted(status=401)):
        with pytest.raises(InvokeError, match="401 Bad credentials"):
            resolve_access_token(APP)


def test_provider_validates_an_app_without_looking_up_a_user():
    provider = GithubProvider.__new__(GithubProvider)
    with (
        patch.object(github_auth.requests, "post", return_value=minted()),
        patch.object(github_auth.requests, "get") as get,
    ):
        provider._validate_credentials(dict(APP))
    get.assert_not_called()

    with patch.object(github_auth.requests, "post", return_value=minted(status=401)):
        github_auth._installation_tokens.clear()
        with pytest.raises(ToolProviderCredentialValidationError, match="Bad credentials"):
            provider._validate_credentials(dict(APP))


def test_provider_still_validates_an_access_token_against_the_user():
    provider = GithubProvider.__new__(GithubProvider)
    with patch.object(github_auth.requests, "get", return_value=SimpleNamespace(status_code=200)) as get:
        provider._validate_credentials({"access_tokens": "ghp_x"})
    assert get.call_args.kwargs["headers"]["Authorization"] == "Bearer ghp_x"
