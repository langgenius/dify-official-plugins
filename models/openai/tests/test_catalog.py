import tomllib
from decimal import Decimal
from pathlib import Path

import pytest
import yaml
from dify_plugin.entities.model import AIModelEntity, ModelFeature
from dify_plugin.entities.model.message import (
    AudioPromptMessageContent,
    DocumentPromptMessageContent,
    UserPromptMessage,
)
from dify_plugin.errors.model import InvokeBadRequestError
from models.llm import chat, responses
from models.llm.llm import OpenAILargeLanguageModel

ROOT = Path(__file__).resolve().parents[1]
MODELS = ROOT / "models"
LLM = MODELS / "llm"

ADDED_MODELS = {
    "gpt-6.3-astra",
    "gpt-transcribe",
    "gpt-6-astra",
    "gpt-6.1-sol",
    "gpt-6.1-terra",
    "gpt-6-sol",
    "gpt-6-luna",
    "chat-latest",
    "gpt-5.1-2025-11-13",
    "gpt-5.2-2025-12-11",
    "gpt-5.2-pro",
    "gpt-5.2-pro-2025-12-11",
    "gpt-5.4-pro-2026-03-05",
    "gpt-5.5-2026-04-23",
    "gpt-5.5-pro-2026-04-23",
    "gpt-audio-1.5",
    "gpt-audio-mini-2025-12-15",
    "gpt-4o-mini-transcribe-2025-12-15",
    "gpt-4o-mini-tts-2025-12-15",
    "gpt-4o-transcribe-diarize",
    "omni-moderation-latest",
}

REMOVED_MODELS = {
    "chatgpt-4o-latest",
    "gpt-3.5-turbo",
    "gpt-3.5-turbo-0125",
    "gpt-3.5-turbo-1106",
    "gpt-3.5-turbo-16k",
    "gpt-3.5-turbo-instruct",
    "gpt-4",
    "gpt-4-0125-preview",
    "gpt-4-1106-preview",
    "gpt-4-turbo",
    "gpt-4-turbo-2024-04-09",
    "gpt-4-turbo-preview",
    "gpt-4o",
    "gpt-4o-2024-05-13",
    "gpt-4o-audio-preview",
    "gpt-4o-audio-preview-2025-06-03",
    "gpt-4o-mini-tts",
    "gpt-4o-mini-tts-2025-03-20",
    "gpt-5-2025-08-07",
    "gpt-5-chat-latest",
    "gpt-5-mini-2025-08-07",
    "gpt-5-nano-2025-08-07",
    "gpt-5-pro-2025-10-06",
    "gpt-5.1-chat-latest",
    "gpt-5.2-chat-latest",
    "gpt-5.3-chat-latest",
    "gpt-audio-mini",
    "gpt-audio-mini-2025-10-06",
    "o1",
    "o1-mini",
    "o1-mini-2024-09-12",
    "o1-preview",
    "o1-preview-2024-09-12",
    "o3-2025-04-16",
    "o3-mini",
    "o3-mini-2025-01-31",
    "o3-pro-2025-06-10",
    "o4-mini",
    "o4-mini-2025-04-16",
    "text-moderation-stable",
}


def _load(path: Path):
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _model_files() -> list[Path]:
    return sorted(
        path for path in MODELS.rglob("*.yaml") if not path.name.startswith("_")
    )


def test_every_model_filename_matches_its_identifier() -> None:
    for path in _model_files():
        data = _load(path)
        assert data["model"] == path.stem
        assert data["model_type"] == path.parent.name.replace("_", "-")


def test_llm_position_covers_standard_models_and_has_no_duplicates() -> None:
    position = _load(LLM / "_position.yaml")
    files = {path.stem for path in LLM.glob("*.yaml") if path.stem != "_position"}

    assert len(position) == len(set(position))
    assert set(position) == files - {"gpt-6-luna-only-for-question-classifier"}


def test_catalog_adds_current_models_and_removes_retired_models() -> None:
    models = {_load(path)["model"] for path in _model_files()}

    assert ADDED_MODELS <= models
    assert REMOVED_MODELS.isdisjoint(models)


def test_llm_parameters_and_prices_are_well_formed() -> None:
    for path in LLM.glob("*.yaml"):
        if path.stem == "_position":
            continue
        data = _load(path)
        parameters = data.get("parameter_rules", [])
        names = [parameter["name"] for parameter in parameters]

        assert len(names) == len(set(names))
        assert data["model_properties"]["context_size"] > 0
        assert Decimal(data["pricing"]["input"]) >= 0
        assert Decimal(data["pricing"]["output"]) >= 0
        assert Decimal(data["pricing"]["unit"]) > 0


@pytest.mark.parametrize(
    ("model", "supports_none", "input_price", "output_price"),
    [
        ("gpt-6.3-astra", False, "8.00", "40.00"),
        ("gpt-6.2-astra", False, "8.00", "40.00"),
        ("gpt-6.2-sol", False, "2.00", "10.00"),
        ("gpt-6-astra", False, "10.00", "50.00"),
        ("gpt-6.1-sol", False, "2.00", "10.00"),
        ("gpt-6.1-terra", True, "1.00", "5.00"),
        ("gpt-6-sol", True, "2.00", "10.00"),
        ("gpt-6-luna", True, "0.10", "0.50"),
    ],
)
def test_gpt_6_catalog_matches_the_api_contract(
    model: str, supports_none: bool, input_price: str, output_price: str
) -> None:
    data = _load(LLM / f"{model}.yaml")
    rules = {rule["name"]: rule for rule in data["parameter_rules"]}
    effort = rules["reasoning_effort"]

    assert data["model_properties"]["context_size"] == 1050000
    assert rules["max_tokens"]["max"] == 128000
    assert effort["options"] == (
        (["none"] if supports_none else []) + ["low", "medium", "high", "xhigh", "max"]
    )
    assert effort["default"] == "medium"
    assert rules["enable_stream"]["default"] is True
    if model.startswith("gpt-6.2-"):
        assert "document" in data["features"]
        assert rules["service_tier"]["options"] == [
            "auto",
            "default",
            "priority",
            "ultrafast",
        ]
    if model == "gpt-6.1-terra":
        assert rules["reasoning_context"]["options"] == ["auto", "current_turn"]
    elif model == "gpt-6.1-sol":
        assert "all_turns" in rules["reasoning_context"]["options"]
    assert {
        "vision",
        "structured-output",
        "multi-tool-call",
        "stream-tool-call",
    } <= set(data["features"])
    assert data["pricing"] == {
        "input": input_price,
        "output": output_price,
        "unit": "0.000001",
        "currency": "USD",
    }


@pytest.mark.parametrize("model", ["gpt-6.2-astra", "gpt-6.2-sol", "gpt-6.3-astra"])
def test_gpt62_protocol_output_limits(model):
    llm = OpenAILargeLanguageModel(
        [AIModelEntity.model_validate(_load(LLM / f"{model}.yaml"))]
    )
    chat_rules = llm._validate_and_filter_model_parameters(
        model, {"max_tokens": 1}, {"api_protocol": "chat"}
    )
    assert chat_rules["max_tokens"] == 1
    with pytest.raises(ValueError, match="max_tokens.*16"):
        llm._validate_and_filter_model_parameters(model, {"max_tokens": 15}, {})
    assert (
        llm._validate_and_filter_model_parameters(model, {"max_tokens": 16}, {})[
            "max_tokens"
        ]
        == 16
    )


def test_astra_audio_is_only_available_through_responses():
    model = "gpt-6.3-astra"
    llm = OpenAILargeLanguageModel(
        [AIModelEntity.model_validate(_load(LLM / f"{model}.yaml"))]
    )
    assert (
        ModelFeature.AUDIO
        not in llm.get_model_schema(model, {"api_protocol": "chat"}).features
    )
    assert ModelFeature.AUDIO in llm.get_model_schema(model, {}).features
    audio = AudioPromptMessageContent(
        format="mp3", mime_type="audio/mpeg", base64_data="SUQz"
    )
    messages = [UserPromptMessage(content=[audio])]
    assert responses.input_items(messages, model)[0]["content"] == [
        {"type": "input_audio", "audio_url": "data:audio/mpeg;base64,SUQz"}
    ]
    with pytest.raises(InvokeBadRequestError):
        responses.input_items(messages, "gpt-6.2-astra")


@pytest.mark.parametrize(
    "params", [{"reasoning_mode": "pro"}, {"service_tier": "ultrafast"}]
)
def test_astra_rejects_incompatible_settings_from_62(params):
    with pytest.raises(InvokeBadRequestError, match="does not support"):
        responses.parameters("gpt-6.3-astra", params, None, None)


def test_document_formats_for_gpt62_protocols():
    pdf = DocumentPromptMessageContent(
        format="pdf", mime_type="application/pdf", base64_data="JVBERi0="
    )
    message = UserPromptMessage(content=[pdf])
    file = {
        "filename": "document.pdf",
        "file_data": "data:application/pdf;base64,JVBERi0=",
    }
    assert chat.message(message)["content"] == [{"type": "file", "file": file}]
    assert responses.input_items([message])[0]["content"] == [
        {"type": "input_file", **file}
    ]

    text = DocumentPromptMessageContent(
        format=".txt", mime_type="text/plain", base64_data="YWJj"
    )
    message = UserPromptMessage(content=[text])
    with pytest.raises(InvokeBadRequestError, match="non-PDF"):
        chat.message(message)
    assert (
        responses.input_items([message])[0]["content"][0]["filename"] == "document.txt"
    )


def test_audio_model_limits_match_the_api_contract() -> None:
    full_voices = {
        "alloy",
        "ash",
        "ballad",
        "cedar",
        "coral",
        "echo",
        "fable",
        "marin",
        "nova",
        "onyx",
        "sage",
        "shimmer",
        "verse",
    }
    legacy_voices = full_voices - {"ballad", "cedar", "marin", "verse"}
    data = _load(MODELS / "tts" / "gpt-4o-mini-tts-2025-12-15.yaml")
    assert {
        voice["mode"] for voice in data["model_properties"]["voices"]
    } == full_voices
    assert data["model_properties"]["word_limit"] == 4096
    for model in ("tts-1", "tts-1-hd"):
        data = _load(MODELS / "tts" / f"{model}.yaml")
        assert {
            voice["mode"] for voice in data["model_properties"]["voices"]
        } == legacy_voices
        assert data["model_properties"]["word_limit"] == 4096

    extensions = {"flac", "mp3", "mp4", "mpeg", "mpga", "m4a", "ogg", "wav", "webm"}
    for path in (MODELS / "speech2text").glob("*.yaml"):
        configured = _load(path)["model_properties"]["supported_file_extensions"]
        assert set(configured.split(",")) == extensions


def test_version_one_is_consistent_and_documented() -> None:
    manifest = _load(ROOT / "manifest.yaml")
    provider = _load(ROOT / "provider" / "openai.yaml")
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    readme = (ROOT / "README.md").read_text(encoding="utf-8")

    assert manifest["version"].startswith("1.")
    assert project["project"]["version"] == manifest["version"]
    assert "Version 1.0 is a major rewrite" in readme
    permissions = manifest["resource"]["permission"]["model"]
    assert permissions["enabled"] is True
    assert all(
        permissions[model_type.replace("-", "_")] is True
        for model_type in provider["supported_model_types"]
    )


def test_code_files_stay_within_the_module_size_limit() -> None:
    paths = [ROOT / "main.py"]
    paths.extend((ROOT / "models").rglob("*.py"))
    paths.extend((ROOT / "provider").rglob("*.py"))
    paths.extend((ROOT / "tests").rglob("*.py"))
    oversized = {
        str(path.relative_to(ROOT)): len(path.read_text(encoding="utf-8").splitlines())
        for path in paths
        if len(path.read_text(encoding="utf-8").splitlines()) > 500
    }

    assert oversized == {}
