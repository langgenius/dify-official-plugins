import io
import threading
import wave
from queue import Queue
from typing import Any

import requests
from dashscope import MultiModalConversation
from dify_plugin.entities.model import (
    AIModelEntity,
    ModelPropertyKey,
    ModelType,
)
from dify_plugin.errors.model import (
    CredentialsValidateFailedError,
    InvokeBadRequestError,
)
from dify_plugin.interfaces.model.tts_model import TTSModel

from models._common import (
    _CommonTongyi,
    custom_model_schema,
    download_dashscope_result,
    get_http_base_address,
    parse_dashscope_response,
    raise_for_dashscope_error,
)

from ..constant import BURY_POINT_HEADER

# DashScope writes int32 placeholder sizes into the RIFF and data chunk headers of
# its streaming WAVE output because the real length is unknown while the stream is
# still being written. Any declared size at or above this threshold is such a
# placeholder and must not be read as a truncation signal.
_STREAMING_WAV_PLACEHOLDER_BYTES = 0x7F000000


def _is_streaming_wav_placeholder(declared_bytes: int) -> bool:
    """Whether a WAVE size field belongs to DashScope's streaming placeholder family."""
    return declared_bytes >= _STREAMING_WAV_PLACEHOLDER_BYTES


def merge_wav_segments(segments: list[bytes]) -> bytes:
    """Join compatible PCM WAVE files into one valid WAVE container.

    DashScope returns one standalone WAVE file for each sentence when input is
    split at the provider word limit. Concatenating those containers produces a
    corrupt file; rebuilding one header around the combined PCM frames keeps
    long TTS output playable by browsers and API consumers.

    DashScope streams those WAVE containers with int32 placeholder sizes in the
    RIFF and data headers, so the declared frame count is meaningless; frames are
    taken from the bytes actually present in each segment.
    """
    if not segments:
        raise InvokeBadRequestError("No audio data returned by DashScope")

    output = io.BytesIO()
    expected_format: tuple[int, int, int, str] | None = None
    try:
        with wave.open(output, "wb") as writer:
            for index, segment in enumerate(segments, start=1):
                with wave.open(io.BytesIO(segment), "rb") as reader:
                    format_ = (
                        reader.getnchannels(),
                        reader.getsampwidth(),
                        reader.getframerate(),
                        reader.getcomptype(),
                    )
                    if format_[3] != "NONE":
                        raise InvokeBadRequestError(
                            f"DashScope returned unsupported compressed WAVE segment {index}"
                        )
                    if expected_format is None:
                        expected_format = format_
                        writer.setnchannels(format_[0])
                        writer.setsampwidth(format_[1])
                        writer.setframerate(format_[2])
                        writer.setcomptype(format_[3], "not compressed")
                    elif format_ != expected_format:
                        raise InvokeBadRequestError(
                            "DashScope returned WAVE segments with incompatible audio formats"
                        )

                    frame_count = reader.getnframes()
                    frames = reader.readframes(frame_count)
                    expected_frame_bytes = (
                        frame_count * reader.getnchannels() * reader.getsampwidth()
                    )
                    if len(frames) != expected_frame_bytes:
                        if not _is_streaming_wav_placeholder(expected_frame_bytes):
                            raise InvokeBadRequestError(
                                f"DashScope returned truncated WAVE segment {index}"
                            )
                        # The declared length is a streaming placeholder, so the payload
                        # length is the truth; drop a trailing partial frame if any.
                        block_align = reader.getnchannels() * reader.getsampwidth()
                        frames = frames[: len(frames) - len(frames) % block_align]
                        if not frames:
                            raise InvokeBadRequestError(
                                f"DashScope returned truncated WAVE segment {index}"
                            )
                    writer.writeframes(frames)
    except (EOFError, wave.Error) as ex:
        raise InvokeBadRequestError(f"DashScope returned an invalid WAVE segment: {ex}") from ex

    return output.getvalue()


# The SpeechSynthesizer API uses model-specific voice IDs. Offer a small
# selection and let DashScope validate other system or custom voices.
_QWEN_AUDIO_31_TTS_VOICES = (
    ("longanlingxin_v3.1", "龙安灵心"),
    ("xunanchuan_v3.1", "许南川"),
    ("longanhuan_v3.1", "龙安欢"),
    ("longanfengyue_v3.1", "龙安风悦"),
)
_QWEN_AUDIO_TTS_VOICES = {
    "qwen-audio-3.1-tts-plus": _QWEN_AUDIO_31_TTS_VOICES,
    "qwen-audio-3.1-tts-flash": _QWEN_AUDIO_31_TTS_VOICES,
    "qwen-audio-3.0-tts-plus": (("longanlingxin", "龙安灵心"), ("longanlufeng", "龙安鲁风")),
    "qwen-audio-3.0-tts-flash": (
        ("longanfengyue", "龙安风悦"),
        ("longanyuanfei", "龙安元妃"),
        ("longanlingxi", "龙安灵希"),
        ("longanxiaoxin", "龙安小昕"),
        ("longanhuan_v3.6", "龙安欢"),
    ),
}
_HTTP_TIMEOUT = (10, 120)


def _synthesize_segment(
    text: str, model: str, voice: str, api_key: str, base_address: str
) -> bytes:
    audio_url = None
    request_id = None
    if model in _QWEN_AUDIO_TTS_VOICES:
        response = requests.post(
            f"{base_address}/services/audio/tts/SpeechSynthesizer",
            headers={**BURY_POINT_HEADER, "Authorization": f"Bearer {api_key}"},
            json={"model": model, "input": {"text": text, "voice": voice, "format": "wav"}},
            timeout=_HTTP_TIMEOUT,
        )
        data = parse_dashscope_response(response)
        request_id = data.get("request_id")
        audio_url = ((data.get("output") or {}).get("audio") or {}).get("url")
    else:
        for chunk in MultiModalConversation.call(
            model=model,
            api_key=api_key,
            text=text,
            voice=voice,
            stream=True,
            base_address=base_address,
        ):
            raise_for_dashscope_error(chunk)
            request_id = getattr(chunk, "request_id", None) or request_id
            audio = getattr(chunk.output, "audio", None)
            if audio:
                audio_url = audio.get("url") or audio_url

    if not audio_url:
        raise InvokeBadRequestError("No audio URL in response")
    return download_dashscope_result(audio_url, request_id, _HTTP_TIMEOUT).content


class TongyiText2SpeechModel(_CommonTongyi, TTSModel):
    """Tongyi text-to-speech models."""

    def get_customizable_model_schema(self, model: str, credentials: dict) -> AIModelEntity:
        voices = _QWEN_AUDIO_TTS_VOICES.get(model)
        if not voices:
            # Custom Qwen-TTS deployments use the same settings as the built-in model.
            preset = self.get_model_schema("qwen3-tts-flash")
            if preset:
                return custom_model_schema(model, ModelType.TTS, preset.model_properties)
            voices = (("Cherry", "芊悦"),)

        languages = ["zh-Hans", "en-US"]
        if model == "qwen-audio-3.1-tts-flash":
            languages.extend(
                ["ja-JP", "ko-KR", "fr-FR", "de-DE", "pt-BR", "it-IT", "vi-VN", "id-ID"]
            )
        return custom_model_schema(
            model,
            ModelType.TTS,
            {
                ModelPropertyKey.DEFAULT_VOICE: voices[0][0],
                ModelPropertyKey.VOICES: [
                    {"mode": voice, "name": name, "language": languages} for voice, name in voices
                ],
                ModelPropertyKey.WORD_LIMIT: 512,
                ModelPropertyKey.AUDIO_TYPE: "wav",
                ModelPropertyKey.MAX_WORKERS: 5,
            },
        )

    def _invoke(
        self,
        model: str,
        tenant_id: str,
        credentials: dict,
        content_text: str,
        voice: str,
        user: str | None = None,
    ) -> Any:
        """
        _invoke text2speech model

        :param model: model name
        :param tenant_id: user tenant id
        :param credentials: model credentials
        :param voice: model timbre
        :param content_text: text content to be translated
        :param user: unique user id
        :return: text translated to audio file
        """
        if not voice or (
            model not in _QWEN_AUDIO_TTS_VOICES
            and voice not in [v["value"] for v in self.get_tts_model_voices(model, credentials)]
        ):
            voice = self._get_model_default_voice(model, credentials)
        return self._tts_invoke_streaming(
            model=model, credentials=credentials, content_text=content_text, voice=voice
        )

    def validate_credentials(self, model: str, credentials: dict, user: str | None = None) -> None:
        try:
            # The generator makes the request only when consumed.
            next(
                self._tts_invoke_streaming(
                    model=model,
                    credentials=credentials,
                    content_text="Hello Dify!",
                    voice=self._get_model_default_voice(model, credentials),
                )
            )
        except Exception as ex:
            raise CredentialsValidateFailedError(str(ex)) from ex

    def _tts_invoke_streaming(
        self, model: str, credentials: dict, content_text: str, voice: str
    ) -> Any:
        word_limit = self._get_model_word_limit(model, credentials)
        base_address = get_http_base_address(credentials)
        result: Queue[bytes | Exception] = Queue()

        def invoke_remote():
            try:
                segments = []
                for sentence in self._split_text_into_sentences(
                    content_text, max_length=word_limit
                ):
                    text = sentence.strip()
                    if text:
                        segments.append(
                            _synthesize_segment(
                                text, model, voice, credentials["dashscope_api_key"], base_address
                            )
                        )
                result.put(merge_wav_segments(segments))
            except Exception as ex:
                result.put(ex)

        threading.Thread(target=invoke_remote, daemon=True).start()
        audio = result.get()
        if isinstance(audio, Exception):
            raise audio
        yield audio
