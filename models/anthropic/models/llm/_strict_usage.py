"""Validate wire counts before the Anthropic SDK can coerce them."""

from collections.abc import Iterator
from typing import Any

import anthropic
import httpx2
from anthropic import Stream
from anthropic.types import (
    ContentBlockDeltaEvent,
    ContentBlockStartEvent,
    ContentBlockStopEvent,
    Message,
    MessageDeltaEvent,
    MessageStartEvent,
    MessageStopEvent,
    MessageStreamEvent,
    RawMessageStreamEvent,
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


def strict_actual_usage(credentials: dict) -> bool:
    flag = credentials.get(STRICT_ACTUAL_USAGE_KEY)
    return flag is True or (isinstance(flag, str) and flag == "true")


def _count(value: Any) -> bool:
    return type(value) is int and value >= 0


def _valid(usage: Any, *required: str) -> bool:
    if not isinstance(usage, dict) or not all(_count(usage.get(k)) for k in required):
        return False
    for key in (
        "input_tokens",
        "output_tokens",
        "cache_creation_input_tokens",
        "cache_read_input_tokens",
    ):
        # A null optional cumulative count leaves the previous value untouched.
        if usage.get(key) is not None and not _count(usage[key]):
            return False
    cache = usage.get("cache_creation")
    if cache is None:
        return True
    # CacheCreation can be null. Both TTL counters are integers when supplied.
    return isinstance(cache, dict) and all(
        _count(cache[k])
        for k in ("ephemeral_5m_input_tokens", "ephemeral_1h_input_tokens")
        if k in cache
    )


def create_response(client: anthropic.Anthropic, payload: dict) -> Message | Iterator:
    try:
        raw = client.messages.with_raw_response.create(**payload)
        if payload["stream"]:
            return _events(raw.parse(to=Stream[dict[str, Any]]))
        body = raw.json()
        if not isinstance(body, dict) or not _valid(
            body.get("usage"), "input_tokens", "output_tokens"
        ):
            raise InvokeBadRequestError(MISSING_USAGE_MESSAGE)
        return raw.parse()
    except (anthropic.AuthenticationError, anthropic.PermissionDeniedError):
        raise InvokeAuthorizationError() from None
    except anthropic.RateLimitError:
        raise InvokeRateLimitError() from None
    except (anthropic.InternalServerError, anthropic.OverloadedError):
        raise InvokeServerUnavailableError() from None
    except (anthropic.APIConnectionError, httpx2.HTTPError):
        raise InvokeConnectionError() from None
    except (anthropic.APIError, ValueError):
        # Proxies can echo request headers and bodies in their errors.
        raise InvokeBadRequestError("Anthropic request failed") from None


_BLOCK_EVENTS = {
    "content_block_start": ContentBlockStartEvent,
    "content_block_delta": ContentBlockDeltaEvent,
    "content_block_stop": ContentBlockStopEvent,
}


def _events(stream: Stream[dict[str, Any]]) -> Iterator[RawMessageStreamEvent]:
    """Keep SDK content/signature assembly, with invalid counters left unset.

    MessageStream dereferences both usage objects when merging snapshots.
    An empty object leaves their fields unset, so the billing handler can
    distinguish a missing count from an explicitly reported zero.
    """
    with stream:
        for event in stream:
            if not isinstance(event, dict):
                raise ValueError("Invalid stream event")
            kind = event.get("type")
            if kind in ("message_delta", "content_block_delta") and not isinstance(
                event.get("delta"), dict
            ):
                raise ValueError("Invalid stream delta")
            if kind == "message_start":
                message = event.get("message")
                if not isinstance(message, dict):
                    raise ValueError("Invalid start message")
                if not _valid(message.get("usage"), "input_tokens"):
                    message = {**message, "usage": {}}
                yield MessageStartEvent.model_construct(type=kind, message=message)
            elif kind == "message_delta":
                if not _valid(event.get("usage"), "output_tokens"):
                    event = {**event, "usage": {}}
                yield MessageDeltaEvent.model_construct(**event)
            elif kind == "message_stop":
                yield MessageStopEvent(type=kind)
                return
            elif kind in _BLOCK_EVENTS:
                yield _BLOCK_EVENTS[kind].model_construct(**event)
    raise InvokeConnectionError("Anthropic stream ended without message_stop")


def guard_stream(events: Iterator[MessageStreamEvent]) -> Iterator[MessageStreamEvent]:
    """Guard lazy reads and MessageStream assembly, which can echo raw tool JSON."""
    try:
        yield from events
    except (
        anthropic.APIError,
        httpx2.HTTPError,
        ValueError,
        TypeError,
        KeyError,
        IndexError,
        AttributeError,
        RuntimeError,
    ):
        raise InvokeConnectionError("Anthropic stream failed") from None
