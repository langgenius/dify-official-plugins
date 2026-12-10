from typing import IO

import requests
from dify_plugin import Speech2TextModel
from dify_plugin.errors.model import CredentialsValidateFailedError


class FonadaLabsSpeech2TextModel(Speech2TextModel):
    def _invoke(self, model: str, credentials: dict, file: IO[bytes], user: str | None = None) -> str:
        base_url = credentials.get("fonadalabs_api_base", "https://api.fonada.ai").rstrip("/")
        response = requests.post(
            f"{base_url}/v3/asr/transcribe",
            headers={"Authorization": f"Bearer {credentials['fonadalabs_api_key']}"},
            files={"file": (getattr(file, "name", "audio"), file, "application/octet-stream")},
            data={"language_id": credentials.get("language_id", "")},
            timeout=1900,
        )
        response.raise_for_status()
        payload = response.json()
        text = payload.get("text") or payload.get("transcript") or payload.get("transcription")
        if not isinstance(text, str) or not text.strip():
            raise RuntimeError("FonadaLabs returned no transcript text")
        return text

    def validate_credentials(self, model: str, credentials: dict) -> None:
        try:
            with open(self._get_demo_file_path(), "rb") as audio_file:
                self._invoke(model, credentials, audio_file)
        except Exception as exc:
            raise CredentialsValidateFailedError(str(exc)) from exc
