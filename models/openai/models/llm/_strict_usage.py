from typing import Any

from openai import Stream

from ..common_openai import field

STRICT_ACTUAL_USAGE_KEY = "__dify_strict_actual_usage__"
MISSING_USAGE_MESSAGE = "Upstream response missing billable usage"


def strict_actual_usage(credentials: dict) -> bool:
    flag = credentials.get(STRICT_ACTUAL_USAGE_KEY)
    return flag is True or (isinstance(flag, str) and flag == "true")


def actual_usage_counts(
    response_usage: Any, input_field: str, output_field: str
) -> tuple[int, int] | None:
    input_tokens = field(response_usage, input_field)
    output_tokens = field(response_usage, output_field)
    if (
        type(input_tokens) is not int
        or type(output_tokens) is not int
        or input_tokens < 0
        or output_tokens < 0
    ):
        return None
    return input_tokens, output_tokens


def create_response(resource: Any, credentials: dict, **params: Any) -> Any:
    if not strict_actual_usage(credentials):
        return resource.create(**params)
    # The SDK's typed parser can coerce bools, floats, and strings to ints.
    # Parse untyped JSON through the same transport and SSE handling.
    raw = resource.with_raw_response.create(**params)
    return raw.parse(
        to=Stream[dict[str, Any]] if params.get("stream") else dict[str, Any]
    )
