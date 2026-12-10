from io import BytesIO
from pathlib import Path
from subprocess import DEVNULL, run
from tempfile import TemporaryDirectory
from time import sleep
import wave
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
        chunk_seconds = int(credentials.get("chunk_seconds", 240))
        if chunk_seconds > 0 and (filename.lower().endswith((".mp4", ".webm", ".mkv", ".mov", ".avi")) or len(content) > 25 * 1024 * 1024):
            return self._transcribe_chunked(content, filename, credentials, chunk_seconds)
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


    def _transcribe_chunked(self, content: bytes, filename: str, credentials: dict, chunk_seconds: int) -> str:
        """Decode media with FFmpeg and transcribe bounded WAV chunks in order."""
        with TemporaryDirectory(prefix="fonadalabs-") as directory:
            source = Path(directory) / (Path(filename).name or "upload")
            decoded = Path(directory) / "audio.wav"
            source.write_bytes(content)
            result = run(["ffmpeg", "-nostdin", "-y", "-i", str(source), "-map", "0:a:0", "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(decoded)], stdout=DEVNULL, stderr=DEVNULL, check=False)
            if result.returncode != 0 or not decoded.exists():
                raise RuntimeError("FonadaLabs could not decode the uploaded media; FFmpeg is required")
            with wave.open(str(decoded), "rb") as audio:
                frames_per_chunk = max(1, chunk_seconds * audio.getframerate())
                chunks = []
                while True:
                    frames = audio.readframes(frames_per_chunk)
                    if not frames:
                        break
                    buffer = BytesIO()
                    with wave.open(buffer, "wb") as chunk:
                        chunk.setnchannels(audio.getnchannels())
                        chunk.setsampwidth(audio.getsampwidth())
                        chunk.setframerate(audio.getframerate())
                        chunk.writeframes(frames)
                    chunks.append(buffer.getvalue())
            transcripts = []
            for index, chunk in enumerate(chunks):
                transcripts.append(self._transcribe_bytes(f"chunk-{index + 1}.wav", chunk, credentials))
            return " ".join(text for text in transcripts if text.strip())

    def _transcribe_bytes(self, filename: str, content: bytes, credentials: dict) -> str:
        original_name = credentials.get("_current_filename")
        credentials["_current_filename"] = filename
        try:
            return self._speech2text_request(content, filename, credentials)
        finally:
            if original_name is None:
                credentials.pop("_current_filename", None)
            else:
                credentials["_current_filename"] = original_name

    def _speech2text_request(self, content: bytes, filename: str, credentials: dict) -> str:
        base_url = credentials.get("fonadalabs_api_base", "https://api.fonada.ai").rstrip("/")
        language_id = credentials.get("language_id", "")
        for attempt in range(_MAX_RETRIES + 1):
            response = requests.post(f"{base_url}/v3/asr/transcribe", headers={"Authorization": f"Bearer {credentials['fonadalabs_api_key']}"}, files={"file": (filename, BytesIO(content), "audio/wav")}, data={"language_id": language_id}, timeout=1900)
            if response.status_code not in _RETRYABLE_STATUS_CODES:
                response.raise_for_status()
                break
            if attempt == _MAX_RETRIES:
                response.raise_for_status()
            sleep(2 ** attempt)
        payload = response.json()
        text = payload.get("text") or payload.get("transcript") or payload.get("transcription")
        if not isinstance(text, str) or not text.strip():
            raise RuntimeError("FonadaLabs returned no transcript text")
        return text.strip()

    @property
    def _invoke_error_mapping(self) -> dict[type[InvokeError], list[type[Exception]]]:
        return {
            InvokeConnectionError: [requests.exceptions.ConnectionError, requests.exceptions.Timeout],
            InvokeAuthorizationError: [CredentialsValidateFailedError],
            InvokeRateLimitError: [],
            InvokeServerUnavailableError: [],
        }
