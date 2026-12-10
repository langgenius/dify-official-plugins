from io import BytesIO
from unittest.mock import Mock, patch

import pytest

from models.fonadalabs.models.fonadalabs.models.speech2text.speech2text import FonadaLabsSpeech2TextModel


CREDENTIALS = {
    "fonadalabs_api_key": "test-key",
    "fonadalabs_api_base": "https://example.test",
    "language_id": "en",
}


def response(payload, status=200):
    result = Mock()
    result.status_code = status
    result.json.return_value = payload
    result.raise_for_status.side_effect = None if status < 400 else RuntimeError("upstream error")
    return result


def test_transcribes_and_sends_expected_request():
    model = FonadaLabsSpeech2TextModel.__new__(FonadaLabsSpeech2TextModel)
    with patch("models.fonadalabs.models.speech2text.speech2text.requests.post", return_value=response({"text": "hello"})) as post:
        result = model._invoke("kapture-v3", CREDENTIALS, BytesIO(b"audio"))

    assert result == "hello"
    call = post.call_args
    assert call.args[0] == "https://example.test/v3/asr/transcribe"
    assert call.kwargs["headers"] == {"Authorization": "Bearer test-key"}
    assert call.kwargs["data"] == {"language_id": "en"}
    assert call.kwargs["files"]["file"][1].read() == b"audio"


@pytest.mark.parametrize("payload", [{"transcript": "hello"}, {"transcription": "hello"}])
def test_accepts_supported_transcript_keys(payload):
    model = FonadaLabsSpeech2TextModel.__new__(FonadaLabsSpeech2TextModel)
    with patch("models.fonadalabs.models.speech2text.speech2text.requests.post", return_value=response(payload)):
        assert model._invoke("kapture-v3", CREDENTIALS, BytesIO(b"audio")) == "hello"


def test_retries_rate_limit_and_reuses_file_bytes():
    model = FonadaLabsSpeech2TextModel.__new__(FonadaLabsSpeech2TextModel)
    limited = response({"error": "busy"}, status=429)
    limited.headers = {"Retry-After": "0"}
    with patch("models.fonadalabs.models.speech2text.speech2text.requests.post", side_effect=[limited, response({"text": "hello"})]) as post, patch("models.fonadalabs.models.speech2text.speech2text.sleep"):
        assert model._invoke("kapture-v3", CREDENTIALS, BytesIO(b"audio")) == "hello"
    assert post.call_count == 2
    assert post.call_args_list[0].kwargs["files"]["file"][1].read() == b"audio"
    assert post.call_args_list[1].kwargs["files"]["file"][1].read() == b"audio"


def test_rejects_missing_transcript():
    model = FonadaLabsSpeech2TextModel.__new__(FonadaLabsSpeech2TextModel)
    with patch("models.fonadalabs.models.speech2text.speech2text.requests.post", return_value=response({})):
        with pytest.raises(RuntimeError, match="no transcript"):
            model._invoke("kapture-v3", CREDENTIALS, BytesIO(b"audio"))
