"""URL and credential wiring checks for the Vuto provider.

`OAICompatLargeLanguageModel` joins `chat/completions` onto the base URL, so a
base URL that already carries a path segment must not gain a second one. These
tests pin the normalization that keeps requests on `https://vuto.ai/v2/...`.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from models.llm.llm import (  # noqa: E402
    DEFAULT_ENDPOINT_URL,
    VutoLargeLanguageModel,
    normalize_endpoint_url,
)


def _credentials() -> dict[str, dict]:
    schema = yaml.safe_load((ROOT / "provider" / "vuto.yaml").read_text("utf-8"))
    items = schema["provider_credential_schema"]["credential_form_schemas"]
    return {item["variable"]: item for item in items}


def test_default_endpoint_is_the_v2_root() -> None:
    assert DEFAULT_ENDPOINT_URL == "https://vuto.ai/v2"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, "https://vuto.ai/v2"),
        ("", "https://vuto.ai/v2"),
        ("   ", "https://vuto.ai/v2"),
        ("https://vuto.ai/v2", "https://vuto.ai/v2"),
        ("https://vuto.ai/v2/", "https://vuto.ai/v2"),
        ("https://vuto.ai/v2/chat/completions", "https://vuto.ai/v2"),
        ("https://vuto.ai/v2/chat/completions/", "https://vuto.ai/v2"),
        ("vuto.ai", "https://vuto.ai/v2"),
        ("vuto.ai/v2", "https://vuto.ai/v2"),
        ("https://gateway.example.com/vuto/v2", "https://gateway.example.com/vuto/v2"),
    ],
)
def test_endpoint_normalization_never_doubles_the_path(raw, expected) -> None:
    assert normalize_endpoint_url(raw) == expected


def test_custom_parameters_set_chat_mode_and_tool_calling() -> None:
    credentials = {"api_key": "sk-test", "endpoint_url": "https://vuto.ai/v2/"}
    VutoLargeLanguageModel._add_custom_parameters(credentials)

    assert credentials["endpoint_url"] == "https://vuto.ai/v2"
    assert credentials["mode"] == "chat"
    assert credentials["function_calling_type"] == "tool_call"
    assert credentials["stream_function_calling"] == "supported"
    assert credentials["vision_support"] == "support"


def test_api_key_is_required_and_secret() -> None:
    credential = _credentials()["api_key"]

    assert credential["type"] == "secret-input"
    assert credential["required"] is True


def test_endpoint_url_is_optional_and_defaults_to_vuto() -> None:
    credential = _credentials()["endpoint_url"]

    assert credential["type"] == "text-input"
    assert credential["required"] is False
    assert credential["default"] == "https://vuto.ai/v2"
