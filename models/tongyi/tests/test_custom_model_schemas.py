"""User-added (Add Model) models must resolve to a schema, otherwise Dify drops
them from the model lists and the default model selectors."""

import io
import wave
from unittest.mock import patch

import dashscope
import pytest
from dashscope.api_entities.dashscope_response import (
    DashScopeAPIResponse,
    ReRankResponse,
)
from dify_plugin.entities.model import FetchFrom, ModelPropertyKey, ModelType
from dify_plugin.errors.model import (
    CredentialsValidateFailedError,
    InvokeAuthorizationError,
)

from models.rerank.rerank import GTERerankModel
from models.speech2text.speech2text import TongyiSpeech2TextModel
from models.text_embedding.text_embedding import TongyiTextEmbeddingModel
from models.tts.tts import TongyiText2SpeechModel


@pytest.mark.parametrize(
    ("model_class", "model_type"),
    [
        (TongyiText2SpeechModel, ModelType.TTS),
        (TongyiSpeech2TextModel, ModelType.SPEECH2TEXT),
        (TongyiTextEmbeddingModel, ModelType.TEXT_EMBEDDING),
        (GTERerankModel, ModelType.RERANK),
    ],
)
def test_custom_model_schema_matches_model_type(model_class, model_type) -> None:
    schema = model_class(model_schemas=[]).get_model_schema(
        "brand-new-model", {"dashscope_api_key": "k", "context_size": "2048"}
    )

    assert schema is not None
    assert schema.model == "brand-new-model"
    assert schema.model_type == model_type
    assert schema.fetch_from == FetchFrom.CUSTOMIZABLE_MODEL


@pytest.mark.parametrize(
    ("model", "default_voice"),
    [
        ("qwen-audio-3.1-tts-plus", "longanlingxin_v3.1"),
        ("qwen-audio-3.1-tts-flash", "longanlingxin_v3.1"),
        ("qwen-audio-3.0-tts-plus", "longanlingxin"),
        ("qwen-audio-3.0-tts-flash", "longanfengyue"),
    ],
)
def test_tts_default_voice_is_selectable(model: str, default_voice: str) -> None:
    tts = TongyiText2SpeechModel(model_schemas=[])
    credentials = {"dashscope_api_key": "test-key"}
    schema = tts.get_model_schema(model, credentials)
    assert schema.model_properties[ModelPropertyKey.DEFAULT_VOICE] == default_voice
    voices = tts.get_tts_model_voices(model, credentials)
    assert default_voice in {voice["value"] for voice in voices}


@pytest.mark.parametrize(
    ("model", "limit"),
    [("qwen-audio-3.1-asr-flash", 7), ("qwen-audio-3.1-asr-flash-filetrans", 100)],
)
def test_speech2text_custom_model_upload_limit(model: str, limit: int) -> None:
    schema = TongyiSpeech2TextModel(model_schemas=[]).get_customizable_model_schema(model, {})

    assert schema.model_properties[ModelPropertyKey.FILE_UPLOAD_LIMIT] == limit


@pytest.mark.parametrize(
    ("name", "sample_rate"),
    [("qwen-audio-3.1-asr-flash", 16000), ("paraformer-realtime-8k-v2", 8000)],
)
def test_speech2text_validation_probes_with_mono_audio(name: str, sample_rate: int) -> None:
    model = TongyiSpeech2TextModel(model_schemas=[])
    seen = {}

    def fake_invoke(_model, _credentials, file, user=None):
        with wave.open(io.BytesIO(file.read()), "rb") as reader:
            seen["channels"] = reader.getnchannels()
            seen["rate"] = reader.getframerate()
        return ""

    with patch.object(TongyiSpeech2TextModel, "_invoke", side_effect=fake_invoke):
        model.validate_credentials(name, {"dashscope_api_key": "k"})

    assert seen == {"channels": 1, "rate": sample_rate}


def test_embedding_and_rerank_use_configured_context_size() -> None:
    credentials = {"context_size": "2048"}

    embedding = TongyiTextEmbeddingModel(model_schemas=[]).get_customizable_model_schema(
        "m", credentials
    )
    rerank = GTERerankModel(model_schemas=[]).get_customizable_model_schema("m", credentials)

    assert embedding.model_properties[ModelPropertyKey.CONTEXT_SIZE] == 2048
    assert rerank.model_properties[ModelPropertyKey.CONTEXT_SIZE] == 2048


@pytest.mark.parametrize("model_class", [TongyiTextEmbeddingModel, GTERerankModel])
@pytest.mark.parametrize("size", ["8k", "0", "-1"])
def test_invalid_context_is_rejected_on_save_but_saved_model_stays_visible(model_class, size):
    model = model_class(model_schemas=[])
    credentials = {"context_size": size, "dashscope_api_key": "k"}
    with (
        patch.object(dashscope.TextEmbedding, "call") as embed,
        patch.object(dashscope.TextReRank, "call") as rerank,
        pytest.raises(CredentialsValidateFailedError, match="context_size"),
    ):
        model.validate_credentials("custom", credentials)
    embed.assert_not_called()
    rerank.assert_not_called()
    schema = model.get_model_schema("custom", credentials)
    assert schema.model_properties[ModelPropertyKey.CONTEXT_SIZE] > 0


def test_rerank_does_not_treat_an_invalid_key_as_an_empty_result():
    model = GTERerankModel(model_schemas=[])
    credentials = {"dashscope_api_key": "invalid"}
    response = ReRankResponse.from_api_response(
        DashScopeAPIResponse(status_code=401, code="InvalidApiKey", message="Invalid key")
    )
    with patch.object(dashscope.TextReRank, "call", return_value=response):
        with pytest.raises(CredentialsValidateFailedError, match="InvalidApiKey"):
            model.validate_credentials("custom", credentials)
        with pytest.raises(InvokeAuthorizationError, match="InvalidApiKey"):
            model.invoke("custom", credentials, "query", ["doc"])


def test_rerank_accepts_a_successful_empty_result():
    model = GTERerankModel(model_schemas=[])
    response = ReRankResponse.from_api_response(
        DashScopeAPIResponse(status_code=200, output={"results": []})
    )
    with patch.object(dashscope.TextReRank, "call", return_value=response):
        result = model.invoke("custom", {"dashscope_api_key": "key"}, "query", ["doc"])
    assert result.docs == []
