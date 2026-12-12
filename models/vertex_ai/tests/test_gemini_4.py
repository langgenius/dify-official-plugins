"""Wave B: Gemini 4 + Nano Banana catalog and request-config behavior."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import yaml
from dify_plugin.entities.model.message import UserPromptMessage
from google.genai import types

from models.llm import llm

LLM_DIR = Path(__file__).parents[1] / "models/llm"
CREDS = {"vertex_project_id": "test-project", "vertex_location": "europe-west4"}


def _load(name):
    return yaml.safe_load((LLM_DIR / f"{name}.yaml").read_text())


@pytest.mark.parametrize(
    "model,price_in,price_out,thinking_default,thinking_options",
    [
        ("gemini-4-carbon", "4.00", "20.00", "Medium", ["Low", "Medium", "High"]),
        ("gemini-4-neon", "3.00", "15.00", "High", ["Low", "Medium", "High", "Xhigh"]),
        ("gemini-4-hydrogen", "1.50", "7.50", "High", ["Low", "Medium", "High", "Xhigh"]),
    ],
)
def test_gemini_4_schema(model, price_in, price_out, thinking_default, thinking_options):
    schema = _load(model)
    assert schema["model"] == model
    assert schema["model_properties"]["context_size"] == 1048576
    assert schema["pricing"]["input"] == price_in
    assert schema["pricing"]["output"] == price_out
    rules = {r["name"]: r for r in schema["parameter_rules"]}
    assert rules["thinking_level"]["default"] == thinking_default
    assert rules["thinking_level"]["options"] == thinking_options
    assert rules["max_output_tokens"]["max"] == 1048576
    # Sampling and service-tier params are not offered: Gemini 4 ignores or
    # rejects them, and the plugin does not implement tier pricing.
    assert not {"temperature", "top_p", "top_k", "thinking_budget", "service_tier"} & rules.keys()
    assert model in llm.GLOBAL_ONLY_MODELS_DEFAULT


def _capture_config(monkeypatch, model, params):
    client = SimpleNamespace(
        models=SimpleNamespace(
            generate_content=Mock(return_value="response"),
            generate_content_stream=Mock(return_value=iter(())),
        )
    )
    create = Mock(return_value=client)
    monkeypatch.setattr(llm.genai, "Client", create)
    instance = llm.VertexAiLargeLanguageModel([])
    monkeypatch.setattr(instance, "_handle_generate_response", lambda *a: "handled")
    instance._generate(model, CREDS, [UserPromptMessage(content="Hi")], params, stream=False)
    return create, client.models.generate_content.call_args.kwargs["config"]


def test_gemini_4_carbon_config_strips_sampling_and_budget(monkeypatch):
    create, config = _capture_config(
        monkeypatch,
        "gemini-4-carbon",
        {
            "temperature": 0.7,
            "top_p": 0.9,
            "top_k": 40,
            "thinking_budget": 1024,
            "thinking_level": "High",
            "include_thoughts": True,
            "max_output_tokens": 65536,
        },
    )
    assert create.call_args.kwargs["location"] == "global"
    assert config.temperature is None
    assert config.top_p is None
    assert config.top_k is None
    assert config.thinking_config.thinking_level == types.ThinkingLevel.HIGH
    assert config.thinking_config.thinking_budget is None


def test_gemini_4_neon_xhigh_goes_on_the_wire(monkeypatch):
    _, config = _capture_config(
        monkeypatch,
        "gemini-4-neon",
        {"thinking_level": "Xhigh", "include_thoughts": True, "max_output_tokens": 65536},
    )
    # SDK 2.33 has no XHIGH enum member: the level must travel via extra_body
    # and must NOT be silently dropped.
    assert config.thinking_config.thinking_level is None
    assert config.thinking_config.include_thoughts is True
    extra_body = config.http_options.extra_body
    assert extra_body["generationConfig"]["thinkingConfig"]["thinkingLevel"] == "XHIGH"


def test_nano_banana_21_keeps_thinking_and_strips_sampling(monkeypatch):
    _, config = _capture_config(
        monkeypatch,
        "gemini-nano-banana-2.1",
        {
            "temperature": 0.7,
            "thinking_level": "Medium",
            "include_thoughts": False,
            "aspect_ratio": "16:9",
            "resolution": "2K",
            "max_output_tokens": 32768,
        },
    )
    assert config.temperature is None
    assert config.thinking_config.thinking_level == types.ThinkingLevel.MEDIUM
    assert config.response_modalities == ["TEXT", "IMAGE"]
    assert config.image_config.aspect_ratio == "16:9"
    assert config.image_config.image_size == "2K"


def test_gemini_3_pro_image_preserves_include_thoughts_only(monkeypatch):
    # Pro Image always thinks at HIGH (level cannot be set), but
    # include_thoughts=false omits intermediate thought parts — it must survive.
    _, config = _capture_config(
        monkeypatch,
        "gemini-3-pro-image",
        {"include_thoughts": False, "thinking_level": "High", "max_output_tokens": 32768},
    )
    assert config.thinking_config is not None
    assert config.thinking_config.include_thoughts is False
    assert config.thinking_config.thinking_level is None
    assert config.response_modalities == ["TEXT", "IMAGE"]


def test_flash_image_preserves_include_thoughts(monkeypatch):
    _, config = _capture_config(
        monkeypatch,
        "gemini-3.1-flash-image",
        {"include_thoughts": False, "thinking_level": "High", "max_output_tokens": 32768},
    )
    assert config.thinking_config is not None
    assert config.thinking_config.include_thoughts is False
    assert config.thinking_config.thinking_level is None


def test_lite_image_documented_limits():
    schema = _load("gemini-3.1-flash-lite-image")
    assert schema["model_properties"]["context_size"] == 65536
    rules = {r["name"]: r for r in schema["parameter_rules"]}
    assert rules["max_output_tokens"]["max"] == 4096
    assert rules["max_output_tokens"]["default"] == 4096
    assert rules["resolution"]["options"] == ["1K"]


def test_pro_image_documented_limits():
    schema = _load("gemini-3-pro-image")
    assert schema["model_properties"]["context_size"] == 65536
    rules = {r["name"]: r for r in schema["parameter_rules"]}
    assert rules["max_output_tokens"]["max"] == 32768
    assert "include_thoughts" in rules
    assert "thinking_level" not in rules
    assert "gemini-3-pro-image" in llm.IMAGE_MODELS_WITHOUT_THINKING_CONFIG


@pytest.mark.parametrize(
    "model",
    ["gemini-nano-banana-3", "gemini-nano-banana-2.1", "gemini-3-pro-image", "gemini-3.1-flash-lite-image"],
)
def test_nano_banana_models_registered(model):
    assert model in llm.IMAGE_GENERATION_MODELS
    assert model in llm.GLOBAL_ONLY_MODELS_DEFAULT
    schema = _load(model)
    assert schema["model"] == model
    assert "structured-output" not in schema["features"]


def test_nano_banana_3_sampling_stripped_and_no_thinking_rules():
    schema = _load("gemini-nano-banana-3")
    rules = {r["name"]: r for r in schema["parameter_rules"]}
    assert "thinking_level" not in rules
    assert "include_thoughts" not in rules
    assert "gemini-nano-banana-3" in llm.NO_SAMPLING_MODELS
    assert "gemini-nano-banana-3" in llm.IMAGE_MODELS_WITHOUT_THINKING_CONFIG
