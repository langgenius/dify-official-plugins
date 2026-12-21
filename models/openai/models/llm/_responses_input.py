import copy
import re
from typing import Any

from dify_plugin.entities.model.message import (
    AssistantPromptMessage,
    DeveloperPromptMessage,
    DocumentPromptMessageContent,
    ImagePromptMessageContent,
    PromptMessage,
    PromptMessageContentType,
    SystemPromptMessage,
    TextPromptMessageContent,
    ToolPromptMessage,
    UserPromptMessage,
)
from dify_plugin.errors.model import InvokeBadRequestError

from ..common_openai import inline_document

OUTPUT_KEY = "responses_output"


def input_items(
    prompt_messages: list[PromptMessage], model: str | None = None
) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for message in prompt_messages:
        if isinstance(
            message,
            (SystemPromptMessage, DeveloperPromptMessage, UserPromptMessage),
        ):
            value = _input_content(
                message.content,
                allow_audio=model == "gpt-6.3-astra"
                and isinstance(message, UserPromptMessage),
            )
            if value not in (None, "", []):
                result.append(
                    {
                        "type": "message",
                        "role": message.role.value,
                        "content": value,
                    }
                )
        elif isinstance(message, AssistantPromptMessage):
            if isinstance(message.opaque_body, dict):
                stored = message.opaque_body.get(OUTPUT_KEY)
                if isinstance(stored, list) and all(
                    isinstance(item, dict) for item in stored
                ):
                    result.extend(copy.deepcopy(stored))
                    continue
            value = _input_content(message.content)
            if value not in (None, "", []):
                result.append(
                    {"type": "message", "role": "assistant", "content": value}
                )
            result.extend(
                {
                    "type": "function_call",
                    "call_id": call.id,
                    "name": call.function.name,
                    "arguments": call.function.arguments,
                }
                for call in message.tool_calls
            )
        elif isinstance(message, ToolPromptMessage):
            result.append(
                {
                    "type": "function_call_output",
                    "call_id": message.tool_call_id,
                    "output": _input_content(message.content) or "",
                }
            )
        else:
            raise InvokeBadRequestError(
                f"Unsupported Responses message: {type(message).__name__}"
            )
    return result


def _input_content(value: Any, *, allow_audio: bool = False) -> Any:
    if isinstance(value, str) or value is None:
        return value
    result = []
    for item in value:
        if isinstance(item, TextPromptMessageContent):
            result.append({"type": "input_text", "text": item.data})
        elif isinstance(item, ImagePromptMessageContent):
            if not item.url and not item.base64_data:
                raise InvokeBadRequestError("Image input must include data")
            result.append(
                {
                    "type": "input_image",
                    "image_url": item.data,
                    "detail": item.detail.value,
                }
            )
        elif isinstance(item, DocumentPromptMessageContent):
            if item.url and not item.url.startswith("data:"):
                result.append({"type": "input_file", "file_url": item.url})
            else:
                result.append({"type": "input_file", **inline_document(item)})
        elif allow_audio and item.type == PromptMessageContentType.AUDIO:
            # https://developers.openai.com/api/docs/guides/audio-understanding
            data = item.data
            if not re.fullmatch(
                r"data:audio/(?:wav|mpeg|mp4|webm|ogg);base64,[A-Za-z0-9+/]+=*", data
            ):
                raise InvokeBadRequestError(
                    "GPT-6.3 Astra requires inline WAV, MP3, M4A, WebM or Ogg audio"
                )
            result.append({"type": "input_audio", "audio_url": data})
        elif item.type in (
            PromptMessageContentType.AUDIO,
            PromptMessageContentType.VIDEO,
        ):
            raise InvokeBadRequestError(
                f"{item.type.value} input requires Chat Completions"
            )
        else:
            raise InvokeBadRequestError(
                f"Unsupported Responses content: {item.type.value}"
            )
    return result
