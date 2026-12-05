from pathlib import Path
import yaml

from models.llm.llm import DEFAULT_ENDPOINT_URL, IteraComputeLargeLanguageModel

PLUGIN_ROOT = Path(__file__).resolve().parent.parent


def test_manifest_and_provider_yaml_are_valid():
    manifest = yaml.safe_load((PLUGIN_ROOT / "manifest.yaml").read_text(encoding="utf-8"))
    assert manifest["name"] == "iteracompute"
    assert manifest["type"] == "plugin"
    assert (PLUGIN_ROOT / "_assets" / manifest["icon"]).is_file()
    assert (PLUGIN_ROOT / "_assets" / manifest["icon_dark"]).is_file()

    provider = yaml.safe_load((PLUGIN_ROOT / "provider" / "iteracompute.yaml").read_text(encoding="utf-8"))
    assert provider["provider"] == "iteracompute"
    assert "llm" in provider["supported_model_types"]


def test_all_predefined_models_match_position_file():
    positions = yaml.safe_load(
        (PLUGIN_ROOT / "models" / "llm" / "_position.yaml").read_text(encoding="utf-8")
    )
    assert "Auto" in positions
    assert len(positions) >= 25

    found_models = set()
    for path in (PLUGIN_ROOT / "models" / "llm").rglob("*.yaml"):
        if path.name == "_position.yaml":
            continue
        cfg = yaml.safe_load(path.read_text(encoding="utf-8"))
        assert cfg["model_type"] == "llm"
        assert cfg["model_properties"]["context_size"] > 0
        assert float(cfg["pricing"]["input"]) > 0
        assert float(cfg["pricing"]["output"]) > 0
        found_models.add(cfg["model"])

    assert set(positions) == found_models


def test_reasoning_wrapper_handles_both_reasoning_fields():
    model = IteraComputeLargeLanguageModel.__new__(IteraComputeLargeLanguageModel)
    content, is_reasoning = model._wrap_thinking_by_reasoning_content(
        {"reasoning": "step 1", "content": ""}, False
    )
    assert content == "<think>\nstep 1"
    assert is_reasoning is True

    content, is_reasoning = model._wrap_thinking_by_reasoning_content(
        {"reasoning_content": " step 2", "content": ""}, True
    )
    assert content == " step 2"
    assert is_reasoning is True

    content, is_reasoning = model._wrap_thinking_by_reasoning_content(
        {"content": "final answer"}, True
    )
    assert content == "\n</think>final answer"
    assert is_reasoning is False


def test_default_endpoint_url():
    assert DEFAULT_ENDPOINT_URL == "https://api.iteracompute.com/v1"
