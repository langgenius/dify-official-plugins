"""Preserve Responses output order across text, images and stateless replay."""

from typing import Any

from dify_plugin.entities.model.message import (
    AssistantPromptMessage,
    ImagePromptMessageContent,
    PromptMessageContentUnionTypes,
    TextPromptMessageContent,
)

from ..common_openai import field

Section = str | ImagePromptMessageContent


def sections(response: Any) -> list[Section]:
    """Keep adjacent text together so stop sequences can span message items."""
    result: list[Section] = []
    pending_text: list[str] = []
    for item in field(response, "output", []) or []:
        item_type = field(item, "type")
        if item_type == "reasoning":
            summary = "".join(
                field(part, "text", "") or ""
                for part in field(item, "summary", []) or []
                if field(part, "type") in (None, "summary_text")
            )
            if summary:
                pending_text.append(f"<think>\n{summary}\n</think>\n")
        elif item_type == "image_generation_call":
            if image := completed_image(item):
                if pending_text:
                    result.append("".join(pending_text))
                    pending_text.clear()
                result.append(image)
        elif item_type == "message":
            item_content = field(item, "content", []) or []
            if isinstance(item_content, str):
                pending_text.append(item_content)
                continue
            for part in item_content:
                if field(part, "type") == "output_text":
                    pending_text.append(field(part, "text", "") or "")
                elif field(part, "type") == "refusal":
                    pending_text.append(field(part, "refusal", "") or "")
    if pending_text:
        result.append("".join(pending_text))
    return result or [field(response, "output_text", "") or ""]


def text(parts: list[Section]) -> str:
    return "".join(part for part in parts if isinstance(part, str))


def for_message(parts: list[Section]) -> str | list[PromptMessageContentUnionTypes]:
    if len(parts) == 1 and isinstance(parts[0], str):
        return parts[0]
    return [
        TextPromptMessageContent(data=part) if isinstance(part, str) else part
        for part in parts
        if part
    ]


def truncate(
    parts: list[Section], stop: list[str] | None
) -> tuple[list[Section], bool]:
    for index, part in enumerate(parts):
        if isinstance(part, str):
            visible = _truncate_text(part, stop)
            if visible != part:
                return [*parts[:index], visible], True
    return parts, False


def _truncate_text(value: str, stop: list[str] | None) -> str:
    positions = [value.find(token) for token in stop or [] if token]
    positions = [position for position in positions if position >= 0]
    result = value[: min(positions)] if positions else value
    if result.count("<think>") > result.count("</think>"):
        result += "\n</think>\n"
    return result


def completed_image(item: Any) -> ImagePromptMessageContent | None:
    result = field(item, "result")
    if field(item, "status") != "completed" or not result:
        return None
    fmt = field(item, "output_format") or "png"
    return ImagePromptMessageContent(
        base64_data=result,
        format=fmt,
        mime_type="image/svg+xml" if fmt == "svg" else f"image/{fmt}",
    )


def restore_images(items: list[dict], message: AssistantPromptMessage) -> None:
    # The image bytes travel in message.content only. Reattach them in output
    # order when replaying a stateless turn, keeping older payloads intact.
    images = (
        part.base64_data
        for part in message.content or []
        if isinstance(part, ImagePromptMessageContent)
    )
    for item in items:
        if item.get("type") == "image_generation_call" and "result" not in item:
            item["result"] = next(images, None)
