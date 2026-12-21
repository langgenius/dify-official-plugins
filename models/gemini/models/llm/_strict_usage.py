"""Validate billable counts before the GenAI SDK can coerce them to ints."""

import json
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

from dify_plugin.errors.model import InvokeBadRequestError
from google.genai import errors, types
from google.genai._gaos.google_genai import GeminiNextGenInteractions
from google.genai._gaos.interactions import Interactions
from google.genai._gaos.lib.compat_errors import wrap_sdk_call
from google.genai._gaos.utils.eventstreaming import Stream
from google.genai.models import Models
from pydantic.alias_generators import to_camel

STRICT_ACTUAL_USAGE_KEY = "__dify_strict_actual_usage__"
MISSING_USAGE_MESSAGE = "Upstream response missing billable usage"


def strict_actual_usage(credentials: dict) -> bool:
    flag = credentials.get(STRICT_ACTUAL_USAGE_KEY)
    return flag is True or (isinstance(flag, str) and flag == "true")


def _count(usage: Any, field: str, *, optional: bool = False) -> int | None:
    default = 0 if optional else None
    if isinstance(usage, dict):
        # Interactions uses snake_case. GenerateContent accepts camelCase
        # aliases and snake_case, but contradictory reports are not billable.
        alias = to_camel(field)
        if not field.startswith("total_") and alias in usage:
            if field in usage:
                return None
            field = alias
        value = usage.get(field, default)
    elif field not in getattr(usage, "model_fields_set", {field}):
        return default
    else:
        value = getattr(usage, field, default)
        # The SDK's continuation merge sets omitted optionals to None.
        # Each wire payload has already rejected explicit nulls.
        if (
            optional
            and value is None
            and isinstance(usage, types.GenerateContentResponseUsageMetadata)
        ):
            return 0
    return value if type(value) is int and value >= 0 else None


def generate_counts(metadata: Any) -> tuple[int, int] | None:
    prompt = _count(metadata, "prompt_token_count")
    tools = _count(metadata, "tool_use_prompt_token_count", optional=True)
    candidates = _count(metadata, "candidates_token_count")
    thoughts = _count(metadata, "thoughts_token_count", optional=True)
    if prompt is None or tools is None or candidates is None or thoughts is None:
        return None
    return prompt + tools, candidates + thoughts


def interaction_counts(usage: Any) -> tuple[int, int] | None:
    prompt = _count(usage, "total_input_tokens")
    output = _count(usage, "total_output_tokens")
    thoughts = _count(usage, "total_thought_tokens", optional=True)
    if prompt is None or output is None or thoughts is None:
        return None
    return prompt, output + thoughts


class _GenerateApiClient:
    """Check decoded HTTP/SSE payloads before GenerateContentResponse parsing.

    GenAI's raw-response config does not support streaming. Keep all request
    serialization, SSE framing, retry and continuation logic in the SDK.
    """

    def __init__(self, client):
        self._client = client
        self.complete = True

    def __getattr__(self, name):
        return getattr(self._client, name)

    def request(self, *args, **kwargs):
        response = self._client.request(*args, **kwargs)
        body = json.loads(response.body or "{}")
        if generate_counts(body.get("usageMetadata")) is None:
            raise InvokeBadRequestError(MISSING_USAGE_MESSAGE)
        return response

    def request_streamed(self, *args, **kwargs):
        # The SDK sums the latest report on each HTTP continuation. Never
        # allow an earlier running total to stand in for a missing final one.
        previous_complete = self.complete
        self.complete = False
        finished = False
        for response in self._client.request_streamed(*args, **kwargs):
            body = json.loads(response.body or "{}")
            candidates = body.get("candidates")
            if candidates and candidates[0].get("finishReason"):
                finished = True
            metadata = body.get("usageMetadata")
            if metadata is not None:
                self.complete = (
                    previous_complete
                    and finished
                    and generate_counts(metadata) is not None
                )
                if not self.complete:
                    body["usageMetadata"] = {}
                    response.body = json.dumps(body)
            yield response


class StrictModels(Models):
    def __init__(self, client):
        super().__init__(_GenerateApiClient(client._api_client))

    def generate_content_stream(self, **kwargs):
        for chunk in super().generate_content_stream(**kwargs):
            # Merging can restore counts from a previous hop into an empty
            # report. Invalidate that report again after SDK aggregation.
            if chunk.usage_metadata is not None and not self._api_client.complete:
                chunk.usage_metadata = types.GenerateContentResponseUsageMetadata()
            yield chunk


def with_terminal_usage(
    chunks: Iterator[types.GenerateContentResponse],
) -> Iterator[types.GenerateContentResponse]:
    """Hold only the finish frame so a following usage-only frame can update it."""
    terminal = None
    for chunk in chunks:
        if not chunk.candidates:
            # A rolling alias can report its billable version separately.
            if terminal is None:
                yield chunk
            else:
                if chunk.usage_metadata is not None:
                    terminal.usage_metadata = chunk.usage_metadata
                if chunk.model_version:
                    terminal.model_version = chunk.model_version
            continue
        if terminal is not None:
            # A repeated candidate must not discard already received text
            # or tool calls. Only the final candidate can settle the stream.
            terminal.candidates[0].finish_reason = None
            yield terminal
            terminal = None
        if chunk.candidates[0].finish_reason:
            terminal = chunk
        else:
            yield chunk
    if terminal is not None:
        yield terminal


def _decode_event(envelope: str) -> Any:
    # The SDK has already decoded the SSE data field as JSON. Preserve
    # attribute access for the existing delta and continuation handlers.
    return json.loads(envelope, object_hook=lambda obj: SimpleNamespace(**obj)).data


class StrictInteractions(GeminiNextGenInteractions):
    """Validate every HTTP response before the SDK combines continuation hops."""

    def __init__(self, client):
        super().__init__(client._api_client)

    def create(self, **kwargs):
        try:
            return super().create(**kwargs)
        except errors.ContinuationInterruptedError as exc:
            if isinstance(exc.__cause__, InvokeBadRequestError):
                raise exc.__cause__ from None
            raise

    def _send_create_once(
        self, prepared, call_kwargs, deadline, token=None, token_owner_id=None
    ):
        request, body = prepared.hop_args(token, token_owner_id)
        resource = Interactions(self.sdk_configuration, parent_ref=self)
        raw = wrap_sdk_call(
            resource.with_raw_response.create,
            **({"request": request} if request is not None else body),
            **call_kwargs,
            timeout=deadline.hop_timeout(),
        )
        if prepared.stream:
            return raw.parse(to=Stream[Any], decoder=_decode_event, sentinel="[DONE]")
        if interaction_counts(raw.json().get("usage")) is None:
            raise InvokeBadRequestError(MISSING_USAGE_MESSAGE)
        return raw.parse()
