import base64
import json

import requests
from dify_plugin.errors.model import (
    InvokeAuthorizationError,
    InvokeBadRequestError,
    InvokeConnectionError,
    InvokeError,
    InvokeRateLimitError,
    InvokeServerUnavailableError,
)
from google.api_core import exceptions as gc_exc
from google.genai import errors as genai_errors


def decode_service_account_info(credentials: dict) -> dict | None:
    """Decode the base64 service-account key credential, if one was provided.

    Invalid base64 or JSON is a credential-shape problem, so it surfaces as a
    bad-request error that names the offending field instead of leaking a raw
    binascii/JSONDecodeError to the caller.
    """
    key = credentials.get("vertex_service_account_key", "")
    if not key:
        return None
    try:
        return json.loads(base64.b64decode(key))
    except Exception as ex:
        raise InvokeBadRequestError(f"Invalid service account key: {ex}") from ex


def map_api_status_error(error: Exception, description_prefix: str) -> InvokeError | None:
    """Map an SDK API error carrying an HTTP status code to a Dify invoke error.

    Handles google-genai ``errors.APIError`` (which has ``code``/``message``)
    and any other SDK error exposing an integer ``status_code`` attribute.
    Returns ``None`` when the error carries no usable status, so callers can
    fall through to their default handling.
    """
    code = getattr(error, "code", None)
    if not isinstance(code, int):
        code = getattr(error, "status_code", None)
    if not isinstance(code, int):
        return None
    message = getattr(error, "message", None) or getattr(error, "status", None) or str(error)
    description = f"{description_prefix} {message}"
    if code == 429:
        return InvokeRateLimitError(description)
    if code in (401, 403):
        return InvokeAuthorizationError(description)
    if code >= 500:
        return InvokeServerUnavailableError(description)
    return InvokeBadRequestError(description)


def map_transport_error(error: Exception) -> InvokeError | None:
    """Map transport-level failures (no HTTP status) to connection errors.

    The genai and mistralai-gcp SDKs ride on httpx/requests; DNS failures,
    refused connections and timeouts surface as those libraries' transport
    exceptions without any status code to map.
    """
    if isinstance(error, requests.RequestException):
        return InvokeConnectionError(f"[vertex_ai] Connection error: {error}")
    if type(error).__module__.startswith("httpx"):
        name = type(error).__name__
        if "Timeout" in name or "Connect" in name or name in ("NetworkError", "TransportError"):
            return InvokeConnectionError(f"[vertex_ai] Connection error: {error}")
    return None


class CommonVertexAi:
    def _transform_invoke_error(self, error: Exception) -> InvokeError:
        # google-genai raises its own errors.APIError hierarchy, which is NOT
        # a subclass of google.api_core exceptions, so the mapping table below
        # alone would miss every Gemini/embedding API error.
        if isinstance(error, genai_errors.APIError):
            mapped = map_api_status_error(error, "[vertex_ai]")
            if mapped is not None:
                return mapped
        transport_mapped = map_transport_error(error)
        if transport_mapped is not None:
            return transport_mapped
        return super()._transform_invoke_error(error)  # type: ignore[misc]

    @property
    def _invoke_error_mapping(self) -> dict[type[InvokeError], list[type[Exception]]]:
        """
        Map vendor/library exceptions to unified plugin errors.
        Keys: errors exposed to callers (InvokeError subclasses). Using InvokeError as a catch-all is safe.
        Values: exception classes raised by SDKs/clients that should be normalized.
        """
        return {
            InvokeConnectionError: [gc_exc.ServiceUnavailable],
            InvokeServerUnavailableError: [gc_exc.InternalServerError],
            InvokeRateLimitError: [gc_exc.ResourceExhausted],
            InvokeAuthorizationError: [gc_exc.PermissionDenied],
            InvokeBadRequestError: [
                gc_exc.InvalidArgument,
                gc_exc.PermissionDenied,
                gc_exc.NotFound,
            ],
        }
