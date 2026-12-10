from __future__ import annotations

from collections.abc import Generator, Iterable
from typing import TYPE_CHECKING, Any

from dify_plugin.entities.model.llm import (
    LLMResult,
    LLMResultChunk,
    LLMResultChunkDelta,
)
from dify_plugin.entities.model.message import (
    AssistantPromptMessage,
    PromptMessage,
    PromptMessageTool,
)
from dify_plugin.errors.model import InvokeBadRequestError, InvokeConnectionError
from openai.types.chat import ChatCompletion

from ..common_openai import apply_gpt62_pricing, field
from . import tokens
from ._strict_usage import (
    MISSING_USAGE_MESSAGE,
    actual_usage_counts,
    strict_actual_usage,
)

if TYPE_CHECKING:
    from .llm import OpenAILargeLanguageModel


def result(
    llm: OpenAILargeLanguageModel,
    response: ChatCompletion | dict,
    model: str,
    credentials: dict,
    prompt_messages: list[PromptMessage],
    tools: list[PromptMessageTool] | None,
    requested_tier: str | None = None,
) -> LLMResult:
    choice = field(response, "choices")[0]
    reply = field(choice, "message")
    content = (field(reply, "content") or "") + (field(reply, "refusal") or "")
    raw_calls = _calls(field(reply, "tool_calls") or [])
    if not raw_calls and (function := field(reply, "function_call")):
        raw_calls = [
            _call(
                field(function, "name") or "",
                field(function, "name") or "",
                field(function, "arguments") or "",
            )
        ]
    calls = (
        raw_calls
        if field(choice, "finish_reason") in ("tool_calls", "function_call")
        else []
    )
    message = AssistantPromptMessage(content=content, tool_calls=calls)
    response_usage = field(response, "usage")
    if strict_actual_usage(credentials):
        counts = actual_usage_counts(
            response_usage, "prompt_tokens", "completion_tokens"
        )
        if counts is None:
            raise InvokeBadRequestError(MISSING_USAGE_MESSAGE)
        prompt_tokens, completion_tokens = counts
    elif response_usage:
        prompt_tokens = response_usage.prompt_tokens
        completion_tokens = response_usage.completion_tokens
    else:
        prompt_tokens = tokens.count_messages(model, prompt_messages, tools)
        completion_tokens = tokens.count_messages(
            model,
            [AssistantPromptMessage(content=content, tool_calls=raw_calls)],
        )
    return LLMResult(
        model=field(response, "model"),
        message=message,
        usage=apply_gpt62_pricing(
            llm._calc_response_usage(
                model, credentials, prompt_tokens, completion_tokens
            ),
            model,
            field(response_usage, "prompt_tokens_details"),
            field(response, "service_tier") or requested_tier,
            field(response, "created"),
        ),
        system_fingerprint=field(response, "system_fingerprint"),
    )


def stream(
    llm: OpenAILargeLanguageModel,
    response: Iterable[Any],
    model: str,
    credentials: dict,
    prompt_messages: list[PromptMessage],
    tools: list[PromptMessageTool] | None,
    requested_tier: str | None = None,
) -> Generator[LLMResultChunk, None, None]:
    text = ""
    usage = None
    finish_reason = None
    response_model = model
    service_tier = requested_tier
    created = None
    fingerprint = None
    strict = strict_actual_usage(credentials)
    fragments: dict[int, dict[str, str]] = {}
    try:
        for chunk in response:
            service_tier = field(chunk, "service_tier") or service_tier
            created = field(chunk, "created") or created
            response_model = field(chunk, "model") or response_model
            fingerprint = field(chunk, "system_fingerprint") or fingerprint
            chunk_usage = field(chunk, "usage")
            choices = field(chunk, "choices")
            # In strict mode, only usage accompanying or following completion
            # is authoritative; an earlier partial snapshot cannot be billed.
            if strict:
                if chunk_usage is not None and (
                    finish_reason is not None
                    or (choices and field(choices[0], "finish_reason"))
                ):
                    usage = chunk_usage
            elif chunk_usage:
                usage = chunk_usage
            if not choices:
                continue
            choice = choices[0]
            delta = field(choice, "delta")
            piece = (field(delta, "content") or "") + (field(delta, "refusal") or "")
            if piece:
                text += piece
                yield _chunk(response_model, piece, field(choice, "index"), fingerprint)
            for part in field(delta, "tool_calls") or []:
                fragment = fragments.setdefault(
                    field(part, "index"),
                    {"id": "", "name": "", "arguments": ""},
                )
                fragment["id"] = field(part, "id") or fragment["id"]
                if function := field(part, "function"):
                    fragment["name"] = field(function, "name") or fragment["name"]
                    fragment["arguments"] += field(function, "arguments") or ""
            if function := field(delta, "function_call"):
                fragment = fragments.setdefault(
                    -1, {"id": "", "name": "", "arguments": ""}
                )
                fragment["name"] = field(function, "name") or fragment["name"]
                fragment["id"] = fragment["name"]
                fragment["arguments"] += field(function, "arguments") or ""
            if reason := field(choice, "finish_reason"):
                finish_reason = reason
    finally:
        _close(response)

    if finish_reason is None:
        raise InvokeConnectionError(
            "OpenAI Chat Completions stream ended without a finish reason"
        )

    calls = (
        [
            _call(item["id"], item["name"], item["arguments"])
            for _, item in sorted(fragments.items())
        ]
        if finish_reason in ("tool_calls", "function_call")
        else []
    )
    if strict:
        counts = actual_usage_counts(usage, "prompt_tokens", "completion_tokens")
    elif usage:
        counts = (usage.prompt_tokens, usage.completion_tokens)
    else:
        prompt_tokens = tokens.count_messages(model, prompt_messages, tools)
        completion_tokens = tokens.count_text(
            model,
            text + "".join(item["arguments"] for _, item in sorted(fragments.items())),
        )
        counts = (prompt_tokens, completion_tokens)
    result_usage = None
    if counts is not None:
        result_usage = apply_gpt62_pricing(
            llm._calc_response_usage(model, credentials, *counts),
            model,
            field(usage, "prompt_tokens_details"),
            service_tier,
            created,
        )
    yield LLMResultChunk(
        model=response_model,
        system_fingerprint=fingerprint,
        delta=LLMResultChunkDelta(
            index=0,
            message=AssistantPromptMessage(content="", tool_calls=calls),
            finish_reason="tool_calls" if calls else finish_reason,
            usage=result_usage,
        ),
    )


def _calls(items: Iterable[Any]) -> list[AssistantPromptMessage.ToolCall]:
    return [
        _call(
            field(item, "id") or "",
            field(field(item, "function"), "name") or "",
            field(field(item, "function"), "arguments") or "",
        )
        for item in items
    ]


def _call(call_id: str, name: str, arguments: str) -> AssistantPromptMessage.ToolCall:
    return AssistantPromptMessage.ToolCall(
        id=call_id,
        type="function",
        function=AssistantPromptMessage.ToolCall.ToolCallFunction(
            name=name,
            arguments=arguments,
        ),
    )


def _chunk(
    model: str, content: str, index: int, fingerprint: str | None
) -> LLMResultChunk:
    return LLMResultChunk(
        model=model,
        system_fingerprint=fingerprint,
        delta=LLMResultChunkDelta(
            index=index,
            message=AssistantPromptMessage(content=content),
        ),
    )


def _close(stream: Any) -> None:
    close = getattr(stream, "close", None)
    if callable(close):
        close()
