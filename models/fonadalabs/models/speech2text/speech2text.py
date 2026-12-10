from io import BytesIO
from time import sleep
from typing import IO

import requests
from dify_plugin import Speech2TextModel
from dify_plugin.errors.model import (
    CredentialsValidateFailedError,
    InvokeAuthorizationError,
    InvokeConnectionError,
    InvokeError,
    InvokeRateLimitError,
    InvokeServerUnavailableError,
)


_RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}
_MAX_RETRIES = 3


class FonadaLabsSpeech2TextModel(Speech2TextModel):
    def _invoke(self, model: str, credentials: dict, file: IO[bytes], user: str | None = None) -> str:
        return self._speech2text_invoke(model, credentials, file)

    def validate_credentials(self, model: str, credentials: dict) -> None:
        try:
            with open(self._get_demo_file_path(), "rb") as audio_file:
                self._speech2text_invoke(model, credentials, audio_file)
        except Exception as exc:
            raise CredentialsValidateFailedError(str(exc)) from exc

    def _speech2text_invoke(self, model: str, credentials: dict, file: IO[bytes]) -> str:
        if not credentials.get("fonadalabs_api_key"):
            raise ValueError("FonadaLabs API key is required")

        content = file.read()
        filename = getattr(file, "name", "audio")
        base_url = credentials.get("fonadalabs_api_base", "https://api.fonada.ai").rstrip("/")
        language_id = credentials.get("language_id", "")

        for attempt in range(_MAX_RETRIES + 1):
            response = requests.post(
                f"{base_url}/v3/asr/transcribe",
                headers={"Authorization": f"Bearer {credentials['fonadalabs_api_key']}"},
                files={"file": (filename, BytesIO(content), "application/octet-stream")},
                data={"language_id": language_id},
                timeout=1900,
            )
            if response.status_code not in _RETRYABLE_STATUS_CODES:
                response.raise_for_status()
                break
            if attempt == _MAX_RETRIES:
                response.raise_for_status()
            retry_after = response.headers.get("Retry-After", "")
            try:
                delay = min(float(retry_after), 30.0) if retry_after else 2**attempt
            except ValueError:
                delay = 2**attempt
            sleep(delay)

        payload = response.json()
        text = payload.get("text") or payload.get("transcript") or payload.get("transcription")
        if not isinstance(text, str) or not text.strip():
            raise RuntimeError("FonadaLabs returned no transcript text")
        return text

    @property
    def _invoke_error_mapping(self) -> dict[type[InvokeError], list[type[Exception]]]:
        return {
            InvokeConnectionError: [requests.exceptions.ConnectionError, requests.exceptions.Timeout],
            InvokeAuthorizationError: [CredentialsValidateFailedError],
            InvokeRateLimitError: [],
            InvokeServerUnavailableError: [],
        }
