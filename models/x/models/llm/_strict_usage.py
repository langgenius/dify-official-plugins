"""Hosted Chat Completions transport. Do not enter the SDK's estimation path."""

import json
from collections.abc import Generator, Iterator

import requests
from dify_plugin import OAICompatLargeLanguageModel
from dify_plugin.config.config import DifyPluginEnv
from dify_plugin.entities.model.llm import (
    LLMResult,
    LLMResultChunk,
    LLMResultChunkDelta,
)
from dify_plugin.entities.model.message import (
    AssistantPromptMessage,
    PromptMessage,
    PromptMessageFunction,
    PromptMessageTool,
)
from dify_plugin.errors.model import (
    InvokeAuthorizationError,
    InvokeBadRequestError,
    InvokeConnectionError,
    InvokeRateLimitError,
    InvokeServerUnavailableError,
)

STRICT_ACTUAL_USAGE_KEY = "__dify_strict_actual_usage__"
MISSING_USAGE_MESSAGE = "Upstream response missing billable usage"
_TIMEOUT = (10, DifyPluginEnv().MAX_REQUEST_TIMEOUT)


def prepare_invocation(credentials: dict, parameters: dict) -> tuple[bool, dict, dict]:
    """Only credentials may opt in. Keep the private key out of both transports."""
    flag = credentials.get(STRICT_ACTUAL_USAGE_KEY)
    strict = flag is True or (isinstance(flag, str) and flag == "true")
    if strict or STRICT_ACTUAL_USAGE_KEY in parameters:
        parameters = dict(parameters)
        parameters.pop(STRICT_ACTUAL_USAGE_KEY, None)
    headers = credentials.get("extra_headers")
    sanitize_headers = isinstance(headers, dict) and any(
        str(key).lower() == STRICT_ACTUAL_USAGE_KEY for key in headers
    )
    if strict or sanitize_headers:
        credentials = dict(credentials)
        credentials.pop(STRICT_ACTUAL_USAGE_KEY, None)
        if sanitize_headers:
            credentials["extra_headers"] = {
                k: v
                for k, v in headers.items()
                if str(k).lower() != STRICT_ACTUAL_USAGE_KEY
            }
    return strict, credentials, parameters


def _counts(usage: object) -> tuple[int, int] | None:
    if not isinstance(usage, dict):
        return None
    prompt = usage.get("prompt_tokens")
    completion = usage.get("completion_tokens")
    if (
        type(prompt) is not int
        or type(completion) is not int
        or min(prompt, completion) < 0
    ):
        return None
    return prompt, completion


def _body(
    llm: OAICompatLargeLanguageModel,
    model: str,
    credentials: dict,
    messages: list[PromptMessage],
    parameters: dict,
    tools: list[PromptMessageTool] | None,
    stop: list[str] | None,
    stream: bool,
) -> dict:
    body = dict(parameters)
    body.pop("api_key", None)
    body["model"] = credentials.get("endpoint_model_name", model)
    body["messages"] = [
        llm._convert_prompt_message_to_dict(m, credentials) for m in messages
    ]
    body["stream"] = stream
    options = body.pop("stream_options", None)
    if stream:
        body["stream_options"] = {**(options or {}), "include_usage": True}
    schema = body.pop("json_schema", None)
    if fmt := body.get("response_format"):
        body["response_format"] = {"type": fmt}
        if fmt == "json_schema":
            try:
                parsed = json.loads(schema)
                if not isinstance(parsed, dict):
                    raise ValueError
            except (TypeError, ValueError):
                raise InvokeBadRequestError("Invalid JSON schema") from None
            body["response_format"]["json_schema"] = parsed
    if tools:
        body["tool_choice"] = "auto"
        body["tools"] = [PromptMessageFunction(function=t).model_dump() for t in tools]
    if stop:
        body["stop"] = stop
    return body


def _post(url: str, credentials: dict, body: dict) -> requests.Response:
    headers = {
        "Content-Type": "application/json",
        "Accept-Charset": "utf-8",
        **(credentials.get("extra_headers") or {}),
    }
    if key := credentials.get("api_key"):
        headers["Authorization"] = f"Bearer {key}"
    try:
        response = requests.post(
            url,
            headers=headers,
            data=json.dumps(body, ensure_ascii=False, allow_nan=False).encode(
                "utf-8", "backslashreplace"
            ),
            timeout=_TIMEOUT,
            stream=body["stream"],
        )
    except (requests.RequestException, ValueError, TypeError):
        raise InvokeConnectionError("Chat Completions request failed") from None
    status = response.status_code
    if status != 200:
        # An error response can echo credentials, headers, and user content.
        response.close()
        if status in (401, 403):
            raise InvokeAuthorizationError()
        if status == 429:
            raise InvokeRateLimitError()
        if status >= 500:
            raise InvokeServerUnavailableError()
        raise InvokeBadRequestError(f"Chat Completions request failed (HTTP {status})")
    if response.encoding in (None, "ISO-8859-1"):
        response.encoding = "utf-8"
    return response


def invoke(
    llm: OAICompatLargeLanguageModel,
    model: str,
    credentials: dict,
    messages: list[PromptMessage],
    parameters: dict,
    tools: list[PromptMessageTool] | None,
    stop: list[str] | None,
    stream: bool,
) -> LLMResult | Generator[LLMResultChunk]:
    url = llm._join_endpoint_url(credentials["endpoint_url"], "chat/completions")
    body = _body(llm, model, credentials, messages, parameters, tools, stop, stream)
    if stream:
        return _stream(llm, model, credentials, url, body)
    response = _post(url, credentials, body)
    try:
        data = response.json()
        if not isinstance(data, dict) or data.get("error"):
            raise InvokeBadRequestError("Invalid Chat Completions response")
        counts = _counts(data.get("usage"))
        if counts is None:
            raise InvokeBadRequestError(MISSING_USAGE_MESSAGE)
        reply = data["choices"][0]["message"]
        tool_calls = reply.get("tool_calls") or []
        if any(not isinstance(call.get("id"), str) for call in tool_calls):
            raise InvokeBadRequestError("Invalid tool call ID")
        message = AssistantPromptMessage(
            content=reply.get("content") or "",
            tool_calls=llm._extract_response_tool_calls(tool_calls),
        )
        return LLMResult(
            model=data.get("model") or model,
            message=message,
            usage=llm._calc_response_usage(model, credentials, *counts),
        )
    except (ValueError, KeyError, IndexError, TypeError, AttributeError):
        raise InvokeBadRequestError("Invalid Chat Completions response") from None
    finally:
        response.close()


def _events(response: requests.Response) -> Iterator[dict]:
    for line in response.iter_lines(decode_unicode=True):
        if isinstance(line, bytes):
            line = line.decode("utf-8")
        line = line.strip()
        if not line or line.startswith((":", "event:", "id:", "retry:")):
            continue
        data = line.removeprefix("data:").lstrip()
        if data == "[DONE]":
            return
        event = json.loads(data)
        if not isinstance(event, dict) or event.get("error"):
            raise InvokeConnectionError("Chat Completions stream failed")
        yield event


def _stream(
    llm: OAICompatLargeLanguageModel,
    model: str,
    credentials: dict,
    url: str,
    body: dict,
) -> Generator[LLMResultChunk]:
    finish_reason = None
    counts = None
    thinking = False
    fragments: dict[int, dict] = {}
    index = 0
    response = _post(url, credentials, body)
    try:
        for event in _events(response):
            choices = event.get("choices", [])
            if not isinstance(choices, list):
                raise InvokeConnectionError("Invalid Chat Completions choices")
            if not choices:
                # Never merge partial pairs or reuse an early usage snapshot.
                if finish_reason and "usage" in event:
                    counts = _counts(event["usage"])
                continue
            if finish_reason:
                raise InvokeConnectionError("Unexpected choice after completion")
            choice = choices[0]
            if reason := choice.get("finish_reason"):
                if reason not in (
                    "stop",
                    "length",
                    "tool_calls",
                    "function_call",
                    "content_filter",
                ):
                    raise InvokeConnectionError("Unexpected completion finish reason")
                finish_reason = reason
                counts = _counts(event.get("usage"))

            delta = choice.get("delta") or {}
            for part in delta.get("tool_calls") or []:
                call = fragments.setdefault(
                    part.get("index", 0),
                    {
                        "type": "function",
                        "id": "",
                        "function": {"name": "", "arguments": ""},
                    },
                )
                # The SDK stringifies arbitrary tool IDs, including echoed error objects.
                if part.get("id") is not None and not isinstance(part["id"], str):
                    raise InvokeConnectionError("Invalid tool call ID")
                call["id"] = part.get("id") or call["id"]
                function = part.get("function") or {}
                call["function"]["name"] = (
                    function.get("name") or call["function"]["name"]
                )
                call["function"]["arguments"] += function.get("arguments") or ""

            # Empty reasoning deltas must not close and reopen a thinking block.
            if thinking and not any(
                delta.get(k)
                for k in (
                    "reasoning_content",
                    "reasoning",
                    "content",
                    "tool_calls",
                    "function_call",
                )
            ):
                continue
            text, thinking = llm._wrap_thinking_by_reasoning_content(delta, thinking)
            if text:
                yield LLMResultChunk(
                    model=model,
                    delta=LLMResultChunkDelta(
                        index=index, message=AssistantPromptMessage(content=text)
                    ),
                )
                index += 1
        calls = llm._extract_response_tool_calls(
            [fragments[i] for i in sorted(fragments)]
        )
    except (
        requests.RequestException,
        ValueError,
        TypeError,
        KeyError,
        IndexError,
        AttributeError,
    ):
        raise InvokeConnectionError("Invalid Chat Completions stream") from None
    finally:
        response.close()

    if not finish_reason:
        raise InvokeConnectionError(
            "Chat Completions stream ended without a finish reason"
        )
    message = AssistantPromptMessage(
        content="\n</think>" if thinking else "", tool_calls=calls
    )
    yield LLMResultChunk(
        model=model,
        delta=LLMResultChunkDelta(
            index=index,
            message=message,
            finish_reason=finish_reason,
            usage=llm._calc_response_usage(model, credentials, *counts)
            if counts is not None
            else None,
        ),
    )
