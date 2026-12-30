"""Provider delegation and SDK transcription checks, without network access."""

from unittest import TestCase
from unittest.mock import MagicMock, patch

from dify_plugin.entities.model import ModelType
from dify_plugin.errors.model import CredentialsValidateFailedError

from models.speech2text.speech2text import FunASRSpeech2TextModel
from provider.funasr import FunASRProvider


CREDENTIALS = {"endpoint_url": "http://127.0.0.1:8000/v1", "api_key": ""}


def _provider() -> FunASRProvider:
    """Build the provider without running the SDK's __init__, as the OpenAI
    plugin's own provider tests do."""
    return object.__new__(FunASRProvider)


def test_valid_credentials_delegate_to_the_speech2text_model():
    provider = _provider()
    model_instance = MagicMock()

    with patch.object(FunASRProvider, "get_model_instance", return_value=model_instance) as get_model:
        provider.validate_provider_credentials(CREDENTIALS)

    get_model.assert_called_once_with(ModelType.SPEECH2TEXT)
    model_instance.validate_credentials.assert_called_once_with(
        model="sensevoice", credentials=CREDENTIALS
    )


def test_unreachable_endpoint_is_rejected():
    """The defect: this used to pass silently, so an unreachable server saved
    green at provider level."""
    provider = _provider()
    model_instance = MagicMock()
    model_instance.validate_credentials.side_effect = CredentialsValidateFailedError(
        "Could not reach FunASR endpoint 'http://127.0.0.1:8000/v1'"
    )

    with patch.object(FunASRProvider, "get_model_instance", return_value=model_instance):
        try:
            provider.validate_provider_credentials(CREDENTIALS)
        except CredentialsValidateFailedError as exc:
            assert "Could not reach FunASR endpoint" in str(exc)
        else:
            raise AssertionError("unreachable endpoint must raise CredentialsValidateFailedError")


def test_unexpected_errors_are_not_swallowed():
    """A non-credential failure must propagate rather than be reported as a
    successful configuration."""
    provider = _provider()
    model_instance = MagicMock()
    error = RuntimeError("boom")
    model_instance.validate_credentials.side_effect = error

    with (
        patch.object(FunASRProvider, "get_model_instance", return_value=model_instance),
        patch.object(FunASRProvider, "get_provider_schema", return_value=MagicMock(provider="funasr")),
    ):
        try:
            provider.validate_provider_credentials(CREDENTIALS)
        except RuntimeError as exc:
            assert exc is error
        else:
            raise AssertionError("unexpected errors must propagate")


class TestTranscriptionValidation(TestCase):
    def test_rejected_transcription_cannot_be_overridden_by_reachable_base_url(self):
        model = FunASRSpeech2TextModel([])
        for status, base_status in ((400, 404), (401, 200), (403, 403), (404, 404), (500, 200)):
            with self.subTest(status=status), patch("requests.post") as post, patch("httpx.get") as get:
                post.return_value.status_code = status
                post.return_value.text = "transcription rejected"
                get.return_value.status_code = base_status

                with self.assertRaisesRegex(CredentialsValidateFailedError, "transcription rejected"):
                    model.validate_credentials("custom-model", CREDENTIALS)

                post.assert_called_once()
                get.assert_not_called()

    def test_transcription_only_server_needs_no_discovery_route(self):
        model = FunASRSpeech2TextModel([])
        for suffix in ("", "/v1/"):
            with self.subTest(suffix=suffix), patch("requests.post") as post, patch("httpx.get") as get:
                post.return_value.status_code = 200
                post.return_value.json.return_value = {"text": "hello"}
                credentials = {"endpoint_url": "http://127.0.0.1:8000" + suffix}

                model.validate_credentials("custom-model", credentials)

                post.assert_called_once()
                self.assertEqual(post.call_args.args[0], "http://127.0.0.1:8000/v1/audio/transcriptions")
                self.assertEqual(post.call_args.kwargs["data"]["model"], "custom-model")
                get.assert_not_called()
