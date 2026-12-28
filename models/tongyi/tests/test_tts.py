import io
import json
import os
import struct
import sys
import wave
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
import requests
from dify_plugin.errors.model import (
    CredentialsValidateFailedError,
    InvokeAuthorizationError,
    InvokeBadRequestError,
    InvokeConnectionError,
    InvokeRateLimitError,
    InvokeServerUnavailableError,
)

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from models.tts.tts import TongyiText2SpeechModel, merge_wav_segments


def _wav(frames: bytes, *, sample_rate: int = 16_000) -> bytes:
    output = io.BytesIO()
    with wave.open(output, "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(sample_rate)
        writer.writeframes(frames)
    return output.getvalue()


def _wav_frames(audio: bytes) -> tuple[int, bytes]:
    with wave.open(io.BytesIO(audio), "rb") as reader:
        return reader.getframerate(), reader.readframes(reader.getnframes())


def test_merge_wav_segments_builds_one_valid_container() -> None:
    first = _wav(b"\x01\x00\x02\x00")
    second = _wav(b"\x03\x00\x04\x00")

    merged = merge_wav_segments([first, second])

    assert merged.startswith(b"RIFF")
    assert merged[8:12] == b"WAVE"
    assert _wav_frames(merged) == (16_000, b"\x01\x00\x02\x00\x03\x00\x04\x00")


def test_merge_wav_segments_rejects_incompatible_formats() -> None:
    with pytest.raises(InvokeBadRequestError, match="incompatible audio formats"):
        merge_wav_segments([_wav(b"\x00\x00"), _wav(b"\x00\x00", sample_rate=24_000)])


def test_merge_wav_segments_rejects_truncated_header() -> None:
    with pytest.raises(InvokeBadRequestError, match="invalid WAVE segment"):
        merge_wav_segments([b"RIFF"])


def test_merge_wav_segments_rejects_truncated_frame_data() -> None:
    truncated_segment = (
        b"RIFF"
        + struct.pack("<I", 40)
        + b"WAVE"
        + b"fmt "
        + struct.pack("<IHHIIHH", 16, 1, 1, 8_000, 16_000, 2, 16)
        + b"data"
        + struct.pack("<I", 4)
        + b"\x00\x00"
    )

    with pytest.raises(InvokeBadRequestError, match="truncated WAVE segment 1"):
        merge_wav_segments([truncated_segment])


def test_long_tts_output_is_merged_before_it_is_emitted() -> None:
    model = TongyiText2SpeechModel(model_schemas=MagicMock())
    first = _wav(b"\x01\x00")
    second = _wav(b"\x02\x00")
    remote_responses = [
        [
            SimpleNamespace(status_code=200, output=SimpleNamespace(audio={"data": "pcm"})),
            SimpleNamespace(status_code=200, output=SimpleNamespace(audio={"url": "first"})),
        ],
        [
            SimpleNamespace(status_code=200, output=SimpleNamespace(audio={"data": "pcm"})),
            SimpleNamespace(status_code=200, output=SimpleNamespace(audio={"url": "second"})),
        ],
    ]

    with (
        patch.object(model, "_get_model_word_limit", return_value=3),
        patch("models.tts.tts.get_http_base_address", return_value=None),
        patch("models.tts.tts.MultiModalConversation.call", side_effect=remote_responses),
        patch(
            "models.tts.tts.requests.get",
            side_effect=[_http_response(200, content=first), _http_response(200, content=second)],
        ),
    ):
        output = list(
            model._tts_invoke_streaming(
                model="qwen3-tts-flash",
                credentials={"dashscope_api_key": "test-key"},
                content_text="abcdef",
                voice="Cherry",
            )
        )

    assert len(output) == 1
    assert _wav_frames(output[0]) == (16_000, b"\x01\x00\x02\x00")


def test_tts_requires_the_final_audio_url() -> None:
    model = TongyiText2SpeechModel(model_schemas=MagicMock())

    with (
        patch.object(model, "_get_model_word_limit", return_value=512),
        patch("models.tts.tts.get_http_base_address", return_value=None),
        patch(
            "models.tts.tts.MultiModalConversation.call",
            return_value=[
                SimpleNamespace(status_code=200, output=SimpleNamespace(audio={"data": "pcm"}))
            ],
        ),
        pytest.raises(InvokeBadRequestError, match="No audio URL in response"),
    ):
        list(
            model._tts_invoke_streaming(
                model="qwen3-tts-flash",
                credentials={"dashscope_api_key": "test-key"},
                content_text="hello",
                voice="Cherry",
            )
        )


def _placeholder_wav(
    frames: bytes, *, sample_rate: int = 24_000, declared_size: int = 0x7FFFFFEB
) -> bytes:
    """Build a WAVE whose data chunk declares DashScope's streaming placeholder size."""
    block_align = 2
    return (
        b"RIFF"
        + struct.pack("<I", declared_size + 36)
        + b"WAVE"
        + b"fmt "
        + struct.pack("<IHHIIHH", 16, 1, 1, sample_rate, sample_rate * block_align, block_align, 16)
        + b"data"
        + struct.pack("<I", declared_size)
        + frames
    )


def test_merge_wav_segments_accepts_streaming_placeholder_sizes() -> None:
    frames = b"\x01\x00\x02\x00\x03\x00"

    merged = merge_wav_segments([_placeholder_wav(frames)])

    assert merged.startswith(b"RIFF")
    assert _wav_frames(merged) == (24_000, frames)


def test_merge_wav_segments_drops_unaligned_placeholder_tail() -> None:
    frames = b"\x01\x00\x02\x00\x03"  # a trailing byte cannot form a frame

    merged = merge_wav_segments([_placeholder_wav(frames)])

    assert _wav_frames(merged) == (24_000, frames[:-1])


def _http_response(
    status_code: int, payload: dict | None = None, content: bytes = b""
) -> requests.Response:
    response = requests.Response()
    response.status_code = status_code
    response._content = json.dumps(payload).encode() if payload is not None else content
    return response


def test_qwen_audio_tts_uses_speech_synthesizer_http_api() -> None:
    model = TongyiText2SpeechModel(model_schemas=[])
    audio = _placeholder_wav(b"\x01\x00\x02\x00")
    response = _http_response(200, {"output": {"audio": {"url": "https://audio"}}})
    with (
        patch("models.tts.tts.requests.post", return_value=response) as post,
        patch("models.tts.tts.requests.get", return_value=_http_response(200, content=audio)),
    ):
        output = list(
            model.invoke(
                model="qwen-audio-3.1-tts-plus",
                tenant_id="tenant",
                credentials={"dashscope_api_key": "test-key", "api_host": "host"},
                content_text="hello",
                voice="longanhuan_v3.1",
            )
        )

    assert post.call_args.args[0] == "https://host/api/v1/services/audio/tts/SpeechSynthesizer"
    assert post.call_args.kwargs["headers"]["Authorization"] == "Bearer test-key"
    assert post.call_args.kwargs["json"] == {
        "model": "qwen-audio-3.1-tts-plus",
        "input": {"text": "hello", "voice": "longanhuan_v3.1", "format": "wav"},
    }
    assert _wav_frames(output[0]) == (24_000, b"\x01\x00\x02\x00")


def test_tts_validation_uses_the_model_default_voice_and_reports_service_errors():
    model = TongyiText2SpeechModel(model_schemas=[])
    error = {"code": "InvalidParameter", "message": "voice not found", "request_id": "rid"}
    with (
        patch("models.tts.tts.requests.post", return_value=_http_response(400, error)) as post,
        pytest.raises(
            CredentialsValidateFailedError, match="voice not found.*InvalidParameter.*rid"
        ),
    ):
        model.validate_credentials("qwen-audio-3.0-tts-flash", {"dashscope_api_key": "test-key"})
    assert post.call_args.kwargs["json"]["input"]["voice"] == "longanfengyue"


def test_qwen_audio_flash_offers_voices_for_japanese_playback():
    model = TongyiText2SpeechModel(model_schemas=[])
    voices = model.get_tts_model_voices(
        "qwen-audio-3.1-tts-flash", {"dashscope_api_key": "test-key"}, language="ja-JP"
    )
    assert "longanlingxin_v3.1" in {voice["value"] for voice in voices}


def test_qwen_audio_keeps_requested_voice_and_skips_blank_segments():
    model = TongyiText2SpeechModel(model_schemas=[])
    response = _http_response(200, {"output": {"audio": {"url": "https://audio"}}})
    audio = _http_response(200, content=_wav(b"\x01\x00", sample_rate=22050))
    with (
        patch("models.tts.tts.requests.post", return_value=response) as post,
        patch("models.tts.tts.requests.get", return_value=audio),
    ):
        result = list(
            model.invoke(
                model="qwen-audio-3.1-tts-flash",
                tenant_id="tenant",
                credentials={"dashscope_api_key": "test-key"},
                content_text="你" * 511 + "。" + "a" * 511 + ".\n",
                voice="longanyuanfei_v3.1",
            )
        )
    inputs = [call.kwargs["json"]["input"] for call in post.call_args_list]
    assert [item["text"] for item in inputs] == ["你" * 511 + "。", "a" * 511 + "."]
    assert all(item["voice"] == "longanyuanfei_v3.1" for item in inputs)
    assert len(result) == 1
    assert _wav_frames(result[0]) == (22050, b"\x01\x00" * 2)


def test_validation_does_not_expose_signed_audio_url_on_download_failure():
    model = TongyiText2SpeechModel(model_schemas=[])
    url = "https://audio.example/file?Signature=private"
    response = _http_response(200, {"output": {"audio": {"url": url}}, "request_id": "req-42"})
    with (
        patch("models.tts.tts.requests.post", return_value=response),
        patch("models.tts.tts.requests.get", side_effect=requests.Timeout(f"Timeout on {url}")),
        pytest.raises(CredentialsValidateFailedError) as exc,
    ):
        model.validate_credentials("qwen-audio-3.1-tts-plus", {"dashscope_api_key": "test-key"})
    assert "req-42" in str(exc.value)
    assert "Signature" not in str(exc.value)


@pytest.mark.parametrize(
    ("status", "code", "expected"),
    [
        (400, "InvalidParameter", InvokeBadRequestError),
        (403, "AccessDenied", InvokeAuthorizationError),
        (429, "Throttling.RateQuota", InvokeRateLimitError),
        (503, "ServiceUnavailable", InvokeServerUnavailableError),
    ],
)
def test_public_tts_preserves_service_errors(status, code, expected):
    model = TongyiText2SpeechModel(model_schemas=[])
    response = _http_response(status, {"code": code, "request_id": "tts-request"})
    with (
        patch("models.tts.tts.requests.post", return_value=response),
        pytest.raises(expected, match="tts-request"),
    ):
        list(
            model.invoke("qwen-audio-3.1-tts-flash", "tenant", {"dashscope_api_key": "k"}, "hi", "")
        )


def test_public_tts_reports_transport_timeouts_as_connection_errors():
    model = TongyiText2SpeechModel(model_schemas=[])
    with (
        patch("models.tts.tts.requests.post", side_effect=requests.Timeout("timed out")),
        pytest.raises(InvokeConnectionError, match="timed out"),
    ):
        list(
            model.invoke(
                model="qwen-audio-3.1-tts-flash",
                tenant_id="tenant",
                credentials={"dashscope_api_key": "test-key"},
                content_text="hello",
                voice="",
            )
        )
