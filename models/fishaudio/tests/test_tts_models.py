from pathlib import Path

import yaml

PLUGIN_DIR = Path(__file__).resolve().parents[1]
TTS_DIR = PLUGIN_DIR / "models" / "tts"

CURRENT_MODELS = ["s2.1-pro", "s2.1-pro-free", "s2-pro", "drama-3"]
LEGACY_MODELS = ["s1", "speech-1.5", "speech-1.6"]


def _load(path: Path):
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _tts_models() -> dict[str, dict]:
    models = {}
    for path in TTS_DIR.glob("*.yaml"):
        if path.name.startswith("_"):
            continue
        declaration = _load(path)
        models[declaration["model"]] = declaration
    return models


def test_tts_order_is_declared_in_provider():
    # Without this key the plugin daemon ignores _position.yaml and lists
    # models in archive order, so the first model would be drama-3.
    provider = _load(PLUGIN_DIR / "provider" / "fishaudio.yaml")
    position_file = provider["models"]["tts"]["position"]

    assert _load(PLUGIN_DIR / position_file) == CURRENT_MODELS


def test_only_current_models_are_offered():
    models = _tts_models()

    offered = sorted(name for name, m in models.items() if not m.get("deprecated"))
    assert offered == sorted(CURRENT_MODELS)


def test_legacy_models_stay_declared_for_saved_settings():
    models = _tts_models()

    for name in LEGACY_MODELS:
        assert name in models
        assert models[name]["deprecated"] is True
