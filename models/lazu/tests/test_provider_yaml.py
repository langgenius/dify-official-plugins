from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent


def _load(relative: str) -> dict | list:
    return yaml.safe_load((ROOT / relative).read_text(encoding="utf-8"))


def test_manifest_points_at_existing_files() -> None:
    manifest = _load("manifest.yaml")
    assert isinstance(manifest, dict)
    assert manifest["name"] == "lazu"
    assert manifest["author"] == "langgenius"
    assert manifest["plugins"]["models"] == ["provider/lazu.yaml"]
    assert manifest["resource"]["permission"]["model"]["llm"] is True
    assert manifest["resource"]["permission"]["model"]["text_embedding"] is True
    assert (ROOT / manifest["privacy"]).is_file()
    assert (ROOT / "_assets" / manifest["icon"]).is_file()
    assert (ROOT / "_assets" / manifest["icon_dark"]).is_file()


def test_provider_schema_and_icons_exist() -> None:
    provider = _load("provider/lazu.yaml")
    assert isinstance(provider, dict)
    assert provider["provider"] == "lazu"
    assert provider["supported_model_types"] == ["llm", "text-embedding"]
    assert set(provider["configurate_methods"]) == {"predefined-model", "customizable-model"}
    for key in ("icon_small", "icon_small_dark", "icon_large", "icon_large_dark"):
        assert (ROOT / "_assets" / provider[key]["en_US"]).is_file()
    for source in [provider["extra"]["python"]["provider_source"]] + provider["extra"]["python"][
        "model_sources"
    ]:
        assert (ROOT / source).is_file()


def test_predefined_models_match_position_lists() -> None:
    llm_positions = _load("models/llm/_position.yaml")
    llm_models = {
        _load(f"models/llm/{p.name}")["model"]
        for p in (ROOT / "models" / "llm").glob("*.yaml")
        if p.name != "_position.yaml"
    }
    assert set(llm_positions) == llm_models

    emb_positions = _load("models/text_embedding/_position.yaml")
    emb_models = {
        _load(f"models/text_embedding/{p.name}")["model"]
        for p in (ROOT / "models" / "text_embedding").glob("*.yaml")
        if p.name != "_position.yaml"
    }
    assert set(emb_positions) == emb_models
