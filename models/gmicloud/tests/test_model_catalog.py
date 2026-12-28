"""Offline checks for the predefined GMI Cloud model catalog.

Every preset must load into the SDK's AIModelEntity, the provider yaml must declare
_position.yaml (the plugin daemon reads the order only through that key), the order
must name each offered preset by model id, and presets GMI no longer lists must stay
declared with ``deprecated: true`` so saved app settings keep resolving.
"""

from pathlib import Path

from dify_plugin.core.utils.yaml_loader import load_yaml_file
from dify_plugin.entities.model import AIModelEntity, ModelFeature

PLUGIN_DIR = Path(__file__).resolve().parents[1]
LLM_DIR = PLUGIN_DIR / "models" / "llm"

# Featured chat models in GMI's public catalog:
# https://ie-api.gmicloud.ai/v1/artifact/get_public_artifacts
CATALOG_MODELS = {
    "deepseek-ai/DeepSeek-V4-Pro",
    "deepseek-ai/DeepSeek-V4.1-Flash",
    "Qwen/Qwen3.8-Max",
    "zai-org/GLM-5.2-FP8",
    "MiniMaxAI/MiniMax-M3",
    "moonshotai/kimi-k3",
}

# The catalog flags image input for these models.
VISION_MODELS = {"MiniMaxAI/MiniMax-M3", "moonshotai/kimi-k3"}

# Missing from both GMI's public catalog and its docs model library.
RETIRED_MODELS = {
    "deepseek-ai/DeepSeek-V3.1",
    "deepseek-ai/DeepSeek-V3.2-Exp",
    "meta-llama/Llama-4-Scout-17B-16E-Instruct",
    "openai/gpt-oss-120b",
    "zai-org/GLM-4.6",
}


def _load(path: Path):
    return load_yaml_file(str(path))


def _presets() -> dict[str, AIModelEntity]:
    presets: dict[str, AIModelEntity] = {}
    for path in sorted(LLM_DIR.glob("*.yaml")):
        if path.name.startswith("_"):
            continue
        entity = AIModelEntity(**_load(path))
        assert entity.model not in presets, f"duplicate model id {entity.model}"
        presets[entity.model] = entity
    return presets


def test_provider_declares_llm_position_file():
    provider = _load(PLUGIN_DIR / "provider" / "gmicloud.yaml")

    assert provider["models"]["llm"]["position"] == "models/llm/_position.yaml"


def test_position_lists_every_offered_preset_by_model_id():
    position = _load(LLM_DIR / "_position.yaml")
    offered = {name for name, entity in _presets().items() if not entity.deprecated}

    assert len(position) == len(set(position))
    assert set(position) == offered


def test_catalog_models_are_offered():
    presets = _presets()

    for name in CATALOG_MODELS:
        entity = presets[name]
        assert not entity.deprecated
        assert ModelFeature.TOOL_CALL in entity.features
        assert (ModelFeature.VISION in entity.features) == (name in VISION_MODELS)


def test_retired_models_stay_declared_for_saved_settings():
    presets = _presets()

    for name in RETIRED_MODELS:
        assert presets[name].deprecated is True
