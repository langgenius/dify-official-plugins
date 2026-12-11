"""Schema checks for the manifest, provider, and curated model YAML."""

from __future__ import annotations

from pathlib import Path

import yaml
from dify_plugin.entities.model import AIModelEntity
from dify_plugin.entities.model.schema import ModelPropertyKey

ROOT = Path(__file__).resolve().parents[1]
ALLOWED_FEATURES = {
    "vision",
    "document",
    "agent-thought",
    "tool-call",
    "multi-tool-call",
    "stream-tool-call",
    "structured-output",
}


def _load(relative: str) -> dict:
    return yaml.safe_load((ROOT / relative).read_text("utf-8"))


def test_manifest_matches_repository_conventions() -> None:
    manifest = _load("manifest.yaml")

    assert manifest["author"] == "langgenius"
    assert manifest["name"] == "vuto"
    assert manifest["type"] == "plugin"
    assert manifest["label"]["en_US"] == "Vuto"
    assert manifest["description"]["en_US"] == "Vuto 2 AI model provider (https://vuto.ai)"
    assert manifest["plugins"]["models"] == ["provider/vuto.yaml"]
    assert manifest["meta"]["runner"]["entrypoint"] == "main"
    assert manifest["meta"]["runner"]["language"] == "python"


def test_declared_icons_exist_and_are_not_the_template() -> None:
    manifest = _load("manifest.yaml")

    for key in ("icon", "icon_dark"):
        icon = ROOT / "_assets" / manifest[key]
        assert icon.is_file()
        content = icon.read_text("utf-8")
        assert "DIFY_MARKETPLACE_TEMPLATE_ICON_DO_NOT_USE" not in content
        assert "<svg" in content


def test_provider_schema_points_at_existing_sources() -> None:
    provider = _load("provider/vuto.yaml")

    assert provider["provider"] == "vuto"
    assert provider["supported_model_types"] == ["llm"]
    assert provider["extra"]["python"]["provider_source"] == "provider/vuto.py"
    assert (ROOT / provider["extra"]["python"]["provider_source"]).is_file()
    for source in provider["extra"]["python"]["model_sources"]:
        assert (ROOT / source).is_file()
    assert provider["help"]["url"]["en_US"] == "https://vuto.ai/console/keys"


def test_position_file_lists_every_curated_model() -> None:
    directory = ROOT / "models" / "llm"
    position = yaml.safe_load((directory / "_position.yaml").read_text("utf-8"))

    assert position == ["vuto-2"]
    assert {
        path.stem for path in directory.glob("*.yaml") if path.name != "_position.yaml"
    } == set(position)


def test_model_yaml_validates_against_the_sdk_entity() -> None:
    schema = _load("models/llm/vuto-2.yaml")
    entity = AIModelEntity.model_validate(schema)

    assert entity.model == "vuto-2"
    assert entity.label.en_us == "Vuto 2"
    assert entity.model_properties[ModelPropertyKey.MODE] == "chat"
    assert entity.model_properties[ModelPropertyKey.CONTEXT_SIZE] == 524288
    assert set(schema["features"]) <= ALLOWED_FEATURES


def test_parameter_rules_cover_the_requested_parameters() -> None:
    schema = _load("models/llm/vuto-2.yaml")
    rules = {rule["name"]: rule for rule in schema["parameter_rules"]}

    assert set(rules) == {
        "temperature",
        "top_p",
        "max_tokens",
        "response_format",
        "reasoning_effort",
    }
    assert rules["max_tokens"]["max"] == 16384
    assert rules["max_tokens"]["default"] == 16384
    assert rules["response_format"]["options"] == ["text", "json_object"]
    assert rules["reasoning_effort"]["options"] == ["low", "medium", "high"]


def test_pricing_is_per_million_tokens_in_usd() -> None:
    pricing = _load("models/llm/vuto-2.yaml")["pricing"]

    assert pricing == {
        "input": "1.00",
        "output": "4.00",
        "unit": "0.000001",
        "currency": "USD",
    }
