"""OpenAI Responses API helpers for Meta Muse models on Vertex AI.

Muse models are managed APIs on the Gemini platform, served statelessly
through the OpenAI-compatible Responses endpoint on the global location:

    POST https://aiplatform.googleapis.com/v1/projects/{project}
        /locations/global/publishers/meta/v1/responses

Chat Completions and ``store: true`` are not supported there, so multi-turn
continuity depends on replaying provider output items (including encrypted
reasoning) from ``AssistantPromptMessage.opaque_body`` — the same contract
the sibling OpenAI plugin uses under the ``responses_output`` key.
"""

from __future__ import annotations

import copy
import json
import logging
import re
from collections.abc import Callable, Iterable, Iterator
from typing import Any

from dify_plugin.entities.model.message import (
    AssistantPromptMessage,
    PromptMessage,
    PromptMessageContentType,
    PromptMessageTool,
    SystemPromptMessage,
    TextPromptMessageContent,
    ToolPromptMessage,
    UserPromptMessage,
)
from dify_plugin.errors.model import (
    InvokeAuthorizationError,
    InvokeBadRequestError,
    InvokeError,
    InvokeRateLimitError,
    InvokeServerUnavailableError,
)

logger = logging.getLogger(__name__)

# Key under which the complete provider output items are stored in
# AssistantPromptMessage.opaque_body (mirrors the sibling OpenAI plugin).
RESPONSES_OUTPUT_KEY = "responses_output"

_THINK_BLOCK_RE = re.compile(r"<think>.*?</think>", re.DOTALL)


def strip_think_blocks(text: str) -> str:
    """Remove <think>…</think> summaries from reconstructed assistant text.

    The summaries were already surfaced to the user as thought content; when
    the native reasoning items are replayed alongside, echoing the summary
    text would duplicate them.
    """
    return _THINK_BLOCK_RE.sub("", text)


def _content_to_text(content: Any) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, TextPromptMessageContent):
                parts.append(item.data or "")
            elif isinstance(item, str):
                parts.append(item)
            else:
                item_type = getattr(item, "type", None)
                if item_type == PromptMessageContentType.IMAGE:
                    parts.append(f"[image: {getattr(item, 'url', None) or 'inline'}]")
                elif item_type is not None:
                    parts.append(f"[{item_type}]")
        return "".join(parts)
    return str(content)


def build_input_items(
    prompt_messages: list[PromptMessage],
    image_url_resolver: Callable[[Any], str],
) -> list[dict[str, Any]]:
    """Build Responses API ``input`` items from Dify prompt messages.

    ``image_url_resolver`` converts an image content block to the
    ``input_image`` URL (data URL or https URL); it is injected so URL
    fetching stays in the caller (SSRF-guarded, size-capped).
    """
    items: list[dict[str, Any]] = []
    for message in prompt_messages:
        if isinstance(message, SystemPromptMessage):
            # System content with blocks: only text blocks are meaningful here.
            text = _content_to_text(message.content)
            if text:
                items.append({"role": "system", "content": [{"type": "input_text", "text": text}]})
            continue

        if isinstance(message, ToolPromptMessage):
            items.append(
                {
                    "type": "function_call_output",
                    "call_id": message.tool_call_id,
                    "output": _content_to_text(message.content),
                }
            )
            continue

        if isinstance(message, AssistantPromptMessage):
            # Replay the provider-native output verbatim when available
            # (reasoning items with encrypted_content included). This is the
            # stateless continuity mechanism: store=true is unsupported.
            opaque = message.opaque_body
            if isinstance(opaque, dict):
                stored = opaque.get(RESPONSES_OUTPUT_KEY)
                if isinstance(stored, list) and stored:
                    items.extend(copy.deepcopy(stored))
                    continue
            text = strip_think_blocks(_content_to_text(message.content))
            # The API rejects empty assistant items; a tool-calling turn may
            # legitimately have no text, so only emit when non-empty.
            if text:
                items.append(
                    {"role": "assistant", "content": [{"type": "output_text", "text": text}]}
                )
            for tool_call in message.tool_calls or []:
                items.append(
                    {
                        "type": "function_call",
                        "call_id": tool_call.id,
                        "name": tool_call.function.name,
                        "arguments": tool_call.function.arguments or "{}",
                    }
                )
            continue

        if isinstance(message, UserPromptMessage):
            if isinstance(message.content, str):
                items.append({"role": "user", "content": message.content})
                continue
            parts: list[dict[str, Any]] = []
            for block in message.content:
                if block.type == PromptMessageContentType.TEXT:
                    parts.append({"type": "input_text", "text": block.data})
                elif block.type == PromptMessageContentType.IMAGE:
                    parts.append({"type": "input_image", "image_url": image_url_resolver(block)})
                else:
                    # Muse on Vertex accepts text and image inputs only.
                    raise InvokeBadRequestError(
                        f"Muse on Vertex AI does not support {block.type} inputs"
                    )
            items.append({"role": "user", "content": parts})
            continue

        raise InvokeBadRequestError(f"Unsupported prompt message type: {type(message).__name__}")

    return items


def build_tools_payload(tools: list[PromptMessageTool] | None) -> list[dict[str, Any]] | None:
    if not tools:
        return None
    return [
        {
            "type": "function",
            "name": tool.name,
            "description": tool.description or "",
            "parameters": tool.parameters or {"type": "object", "properties": {}},
            "strict": False,
        }
        for tool in tools
    ]


def build_request_payload(
    *,
    model: str,
    prompt_messages: list[PromptMessage],
    model_parameters: dict,
    tools: list[PromptMessageTool] | None,
    stream: bool,
    image_url_resolver: Callable[[Any], str],
) -> dict[str, Any]:
    """Assemble the Responses API request body for a Muse model.

    Only parameters the Vertex Muse endpoint documents are forwarded:
    reasoning effort, max output tokens, tools (auto choice only) and the
    structured-output format. Temperature/top_p/stop are deliberately not
    declared in the model yamls and not forwarded.
    """
    payload: dict[str, Any] = {
        "model": model,
        "input": build_input_items(prompt_messages, image_url_resolver),
        "stream": stream,
        "store": False,
    }

    effort = model_parameters.get("reasoning_effort")
    if isinstance(effort, str) and effort:
        payload["reasoning"] = {"effort": effort.lower()}

    max_output_tokens = model_parameters.get("max_output_tokens")
    if isinstance(max_output_tokens, int) and max_output_tokens > 0:
        payload["max_output_tokens"] = max_output_tokens

    tools_payload = build_tools_payload(tools)
    if tools_payload:
        payload["tools"] = tools_payload
        # Vertex Muse endpoints only support tool_choice "auto".
        payload["tool_choice"] = "auto"

    json_schema = model_parameters.get("json_schema")
    if json_schema:
        schema = json.loads(json_schema) if isinstance(json_schema, str) else json_schema
        if isinstance(schema, dict) and schema:
            payload["text"] = {
                "format": {
                    "type": "json_schema",
                    "name": "structured_output",
                    "schema": schema,
                    "strict": True,
                }
            }

    return payload


def parse_sse_events(lines: Iterable[str]) -> Iterator[dict[str, Any]]:
    """Parse an SSE line stream into Responses event dicts.

    Compliant with the SSE spec: an event's ``data:`` payload may span
    multiple lines (joined with ``\\n``) and events are delimited by a blank
    line. ``[DONE]`` terminates the stream.
    """
    data_lines: list[str] = []

    def flush() -> dict[str, Any] | None:
        if not data_lines:
            return None
        raw = "\n".join(data_lines)
        data_lines.clear()
        if raw.strip() == "[DONE]":
            return {"_done": True}
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as ex:
            raise InvokeError(f"Invalid SSE payload from Muse endpoint: {ex}") from ex
        return parsed if isinstance(parsed, dict) else None

    for raw_line in lines:
        # SSE is UTF-8 by specification; decode bytes explicitly instead of
        # relying on the response encoding (requests defaults to ISO-8859-1
        # for text/* without a charset, corrupting non-ASCII deltas).
        line = (
            raw_line.decode("utf-8", errors="replace")
            if isinstance(raw_line, (bytes, bytearray))
            else raw_line
        )
        if line == "":
            event = flush()
            if event is not None:
                if event.get("_done"):
                    return
                yield event
            continue
        if line.startswith("data:"):
            data_lines.append(line[len("data:"):].lstrip())
        # event:/id:/retry:/comment lines carry no payload for this API.

    event = flush()
    if event is not None and not event.get("_done"):
        yield event


def map_http_status_error(status_code: int, body: str) -> InvokeError:
    snippet = (body or "").strip()[:512]
    description = f"[vertex_ai] Muse request failed ({status_code}): {snippet}"
    if status_code == 429:
        return InvokeRateLimitError(description)
    if status_code in (401, 403):
        return InvokeAuthorizationError(description)
    if status_code >= 500:
        return InvokeServerUnavailableError(description)
    return InvokeBadRequestError(description)


def map_failed_event_error(error: Any) -> InvokeError:
    """Map a Responses ``response.failed`` / ``error`` event to an InvokeError."""
    message = "unknown error"
    code = ""
    if isinstance(error, dict):
        message = str(error.get("message") or message)
        code = str(error.get("code") or "")
    description = f"[vertex_ai] Muse response failed: {message}"
    lowered = code.lower()
    if "rate" in lowered or "429" in lowered:
        return InvokeRateLimitError(description)
    if "auth" in lowered or "401" in lowered or "403" in lowered:
        return InvokeAuthorizationError(description)
    if "invalid" in lowered or "400" in lowered:
        return InvokeBadRequestError(description)
    return InvokeServerUnavailableError(description)


def extract_output_text(output_items: list[dict[str, Any]]) -> tuple[str, list[str]]:
    """Return (visible text, reasoning summaries) from Responses output items."""
    text_parts: list[str] = []
    summaries: list[str] = []
    for item in output_items:
        item_type = item.get("type")
        if item_type == "message":
            for part in item.get("content") or []:
                if not isinstance(part, dict):
                    continue
                if part.get("type") in ("output_text", "text"):
                    text_parts.append(str(part.get("text") or ""))
                elif part.get("type") == "refusal":
                    # Refusals are ordinary model output the user must see;
                    # dropping them would read as a blank successful answer.
                    text_parts.append(str(part.get("refusal") or ""))
        elif item_type == "reasoning":
            for summary in item.get("summary") or []:
                if isinstance(summary, dict) and summary.get("type") == "summary_text":
                    summaries.append(str(summary.get("text") or ""))
    return "".join(text_parts), summaries
