from pathlib import Path
from typing import ClassVar

import pytest
import yaml
from dify_plugin.entities.model.message import UserPromptMessage
from google.genai import types

from models.llm import google as google_module
from models.llm.google import GEMINI_API_VERSION, GoogleLargeLanguageModel

MODEL_DIR = Path(__file__).parents[1] / "models" / "llm"

# specs.reasoning_options from https://aihubmix.com/api/v1/models: Helium, Hydrogen and
# Neon expose xhigh and default to high; Carbon and Argon stop at high and default to medium.
GEMINI_THINKING = {
    "gemini-helium": (["Low", "Medium", "High", "XHigh"], "High"),
    "gemini-4-hydrogen": (["Low", "Medium", "High", "XHigh"], "High"),
    "gemini-4-neon": (["Low", "Medium", "High", "XHigh"], "High"),
    "gemini-4-carbon": (["Low", "Medium", "High"], "Medium"),
    "gemini-4-argon": (["Low", "Medium", "High"], "Medium"),
}


def _schema(model: str) -> dict:
    return yaml.safe_load((MODEL_DIR / f"{model}.yaml").read_text(encoding="utf-8"))


@pytest.mark.parametrize("model, expected", GEMINI_THINKING.items())
def test_gemini_schemas_expose_thinking_and_tool_controls(model: str, expected: tuple) -> None:
    options, default = expected
    rules = {rule["name"]: rule for rule in _schema(model)["parameter_rules"]}

    assert rules["thinking_level"]["options"] == options
    assert rules["thinking_level"]["default"] == default
    # Gemini 4 rejects thinking_budget, so only thinking_level is exposed.
    assert "thinking_budget" not in rules
    assert rules["include_thoughts"]["type"] == "boolean"
    assert rules["include_thoughts"]["default"] is False
    assert rules["media_resolution"]["options"] == ["Default", "Low", "Medium", "High"]
    assert rules["service_tier"]["options"] == ["flex", "standard", "priority"]
    for name in ("grounding", "url_context", "code_execution"):
        assert rules[name]["type"] == "boolean"
    assert rules["max_output_tokens"]["max"] == 65536
    assert "json_schema" in rules


def test_gemini_client_pins_v1beta_api_version(monkeypatch) -> None:
    class _Models:
        def generate_content_stream(self, **kwargs):
            return iter(())

    class _Client:
        instances: ClassVar[list["_Client"]] = []

        def __init__(self, **kwargs) -> None:
            self.kwargs = kwargs
            self.models = _Models()
            type(self).instances.append(self)

    _Client.instances = []
    monkeypatch.setattr(google_module.genai, "Client", _Client)

    GoogleLargeLanguageModel([])._generate(
        model="gemini-4-hydrogen",
        credentials={"api_key": "test-key", "api_url": "https://aihubmix.com"},
        prompt_messages=[UserPromptMessage(content="Hello")],
        model_parameters={},
        stream=True,
    )

    assert GEMINI_API_VERSION == "v1beta"
    http_options = _Client.instances[0].kwargs["http_options"]
    assert http_options["base_url"] == "https://aihubmix.com/gemini"
    assert http_options["api_version"] == "v1beta"


@pytest.mark.parametrize("level", ["XHigh", "xhigh"])
def test_thinking_level_maps_xhigh(level: str) -> None:
    config = types.GenerateContentConfig()
    GoogleLargeLanguageModel._set_thinking_config(
        config=config,
        model_parameters={"include_thoughts": False, "thinking_level": level},
        model_name="gemini-4-hydrogen",
    )

    assert config.thinking_config.thinking_level == types.ThinkingLevel.XHIGH
    assert config.thinking_config.thinking_budget is None
