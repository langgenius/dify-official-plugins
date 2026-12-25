from pathlib import Path
from types import SimpleNamespace

import yaml

from tools import tts as tts_module

PLUGIN_DIR = Path(__file__).resolve().parents[1]

CURRENT_MODELS = ["s3-pro", "s2.1-pro", "s2-pro", "drama-3"]
LEGACY_MODELS = ["s1", "speech-1.6", "speech-1.5"]


def _model_parameter() -> dict:
    declaration = yaml.safe_load((PLUGIN_DIR / "tools" / "tts.yaml").read_text(encoding="utf-8"))
    return next(p for p in declaration["parameters"] if p["name"] == "model")


def test_current_models_come_first_and_s3_pro_is_default():
    parameter = _model_parameter()
    values = [option["value"] for option in parameter["options"]]

    assert parameter["default"] == "s3-pro"
    # Dify rejects a saved value that is no longer an option, so the legacy
    # models must stay in the list for existing workflows to keep running.
    assert values == CURRENT_MODELS + LEGACY_MODELS


def test_legacy_models_are_labelled_deprecated():
    for option in _model_parameter()["options"]:
        deprecated = option["value"] in LEGACY_MODELS
        assert ("(deprecated)" in option["label"]["en_US"]) is deprecated
        assert option["label"]["en_US"].startswith(option["value"])


def test_model_is_sent_and_falls_back_to_the_default(monkeypatch):
    sent = []

    class FakeSession:
        def __init__(self, *args, **kwargs):
            pass

        def tts(self, request, backend):
            sent.append(backend)
            yield b"audio"

    monkeypatch.setattr(tts_module, "Session", FakeSession)
    tool = tts_module.Fishaudio(
        runtime=SimpleNamespace(credentials={"api_key": "test", "api_base": "https://example.test"}),
        session=None,
    )
    parameters = {"content": "Hello", "voice_id": "voice"}

    list(tool._invoke(parameters))
    list(tool._invoke({**parameters, "model": "drama-3"}))

    assert sent == [_model_parameter()["default"], "drama-3"]
