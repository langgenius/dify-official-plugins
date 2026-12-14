"""Keep DashScope's missing token counts distinct from explicit zeroes."""

from typing import Any

from dashscope import Generation, MultiModalConversation
from dashscope.api_entities.dashscope_response import DashScopeAPIResponse
from dashscope.client.base_api import BaseApi

STRICT_ACTUAL_USAGE_KEY = "__dify_strict_actual_usage__"
MISSING_USAGE_MESSAGE = "Upstream response missing billable usage"


def strict_actual_usage(credentials: dict) -> bool:
    flag = credentials.get(STRICT_ACTUAL_USAGE_KEY)
    return flag is True or (isinstance(flag, str) and flag == "true")


def actual_usage_counts(usage: Any) -> tuple[int, int] | None:
    if isinstance(usage, dict):
        prompt = usage.get("input_tokens")
        completion = usage.get("output_tokens")
    else:
        prompt = getattr(usage, "input_tokens", None)
        completion = getattr(usage, "output_tokens", None)
    if (
        type(prompt) is int
        and type(completion) is int
        and prompt >= 0
        and completion >= 0
    ):
        return prompt, completion
    return None


def _preserve_usage(response: DashScopeAPIResponse) -> DashScopeAPIResponse:
    if response.status_code == 200:
        # Both SDK usage constructors default omitted fields to 0. Supply
        # explicit None before conversion and keep usage-only SSE frames.
        raw = response.usage
        fields = raw if isinstance(raw, dict) else {}
        response.usage = {
            "input_tokens": fields.get("input_tokens"),
            "output_tokens": fields.get("output_tokens"),
            "reported": raw is not None,
        }
        if response.output is None:
            response.output = {}
    return response


class _StrictBaseApi(BaseApi):
    """Intercept the SDK's super().call() before it builds typed responses.

    Keep the SDK request builders, media preprocessing and SSE parser intact.
    Only the two strict subclasses use this base, even for concurrent calls.
    """

    @classmethod
    def call(cls, **kwargs):
        response = super().call(**kwargs)
        if kwargs.get("stream"):
            return (_preserve_usage(frame) for frame in response)
        return _preserve_usage(response)


class StrictGeneration(Generation, _StrictBaseApi):
    pass


class StrictMultiModalConversation(MultiModalConversation, _StrictBaseApi):
    pass
