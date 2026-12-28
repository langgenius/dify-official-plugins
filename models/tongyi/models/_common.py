import re
import time
from collections.abc import Mapping
from typing import Any

import requests
from dashscope.common.error import (
    AuthenticationError,
    InvalidParameter,
    RequestFailure,
    ServiceUnavailableError,
    UnsupportedHTTPMethod,
    UnsupportedModel,
)
from dify_plugin.entities.model import (
    AIModelEntity,
    FetchFrom,
    I18nObject,
    ModelPropertyKey,
    ModelType,
)
from dify_plugin.errors.model import (
    CredentialsValidateFailedError,
    InvokeAuthorizationError,
    InvokeBadRequestError,
    InvokeConnectionError,
    InvokeError,
    InvokeRateLimitError,
    InvokeServerUnavailableError,
)

DEFAULT_API_HOST = "dashscope.aliyuncs.com"
INTL_API_HOST = "dashscope-intl.aliyuncs.com"

# Paths appended to the API host. Model Studio keeps these identical across the
# shared DashScope hosts and the per-workspace hosts, so only the host varies.
HTTP_API_PATH = "/api/v1"
WS_API_PATH = "/api-ws/v1/inference"
COMPATIBLE_API_PATH = "/compatible-mode/v1"

DEFAULT_HTTP_BASE_ADDRESS = f"https://{DEFAULT_API_HOST}{HTTP_API_PATH}"
DEFAULT_WS_BASE_ADDRESS = f"wss://{DEFAULT_API_HOST}{WS_API_PATH}"
INTL_HTTP_BASE_ADDRESS = f"https://{INTL_API_HOST}{HTTP_API_PATH}"
INTL_WS_BASE_ADDRESS = f"wss://{INTL_API_HOST}{WS_API_PATH}"

_KNOWN_API_PATHS = (COMPATIBLE_API_PATH, WS_API_PATH, HTTP_API_PATH)


def normalize_api_host(api_host: str | None) -> str:
    """Reduce a user-supplied API host to a bare ``host[:port]``.

    Model Studio hands out a bare host (e.g. ``llm-xxx.cn-beijing.maas.aliyuncs.com``),
    but users routinely paste a full Base URL instead. Accept both by stripping the
    scheme and any of the documented API paths.

    :param api_host: raw credential value, may be None or blank
    :return: normalized host, or an empty string when nothing usable was given
    """
    host = (api_host or "").strip()
    if not host:
        return ""
    host = re.sub(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", "", host)
    host = host.strip("/")
    for path in _KNOWN_API_PATHS:
        suffix = path.strip("/")
        if host.lower().endswith(f"/{suffix}"):
            host = host[: -(len(suffix) + 1)]
            break
    return host.strip("/")


def get_api_host(credentials: Mapping[str, str]) -> str:
    """Resolve the API host to call.

    A custom ``api_host`` wins so workspace-specific hosts can be used; otherwise
    fall back to the shared DashScope hosts selected by ``use_international_endpoint``.
    """
    api_host = normalize_api_host(credentials.get("api_host"))
    if api_host:
        return api_host
    if credentials.get("use_international_endpoint", "false") == "true":
        return INTL_API_HOST
    return DEFAULT_API_HOST


def get_http_base_address(credentials: Mapping[str, str]) -> str:
    return f"https://{get_api_host(credentials)}{HTTP_API_PATH}"


def get_ws_base_address(credentials: Mapping[str, str]) -> str:
    return f"wss://{get_api_host(credentials)}{WS_API_PATH}"


def get_compatible_base_url(credentials: Mapping[str, str]) -> str:
    """OpenAI-compatible Base URL, used by models without a DashScope-native API."""
    return f"https://{get_api_host(credentials)}{COMPATIBLE_API_PATH}"


def has_custom_api_host(credentials: Mapping[str, str]) -> bool:
    return bool(normalize_api_host(credentials.get("api_host")))


def custom_model_schema(
    model: str, model_type: ModelType, properties: dict[ModelPropertyKey, Any]
) -> AIModelEntity:
    return AIModelEntity(
        model=model,
        label=I18nObject(en_us=model, zh_hans=model),
        model_type=model_type,
        fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
        model_properties=properties,
    )


def custom_context_size(credentials: Mapping, default: int, *, validate: bool = False) -> int:
    """Reject bad input on save, but keep already saved models selectable."""
    value = credentials.get("context_size")
    if value is None or value == "":
        return default
    try:
        size = int(value)
    except (TypeError, ValueError):
        size = 0
    if size > 0:
        return size
    if validate:
        raise CredentialsValidateFailedError("context_size must be a positive integer")
    return default


class DashScopeError(ValueError):
    """Keep service error fields separate from the diagnostic text."""

    def __init__(self, status, code, message, request_id):
        self.status = status
        self.code = code
        self.message = message
        super().__init__(
            f"DashScope error: {message or 'Unknown DashScope error'} "
            f"(status: {status or 'Unknown'}, code: {code or 'Unknown'}, "
            f"request_id: {request_id or 'Unknown'})"
        )


def raise_for_dashscope_error(response) -> None:
    if response.status_code != 200:
        raise DashScopeError(
            response.status_code,
            getattr(response, "code", None),
            getattr(response, "message", None),
            getattr(response, "request_id", None),
        )


def parse_dashscope_response(response: requests.Response) -> dict:
    request_id = response.headers.get("x-request-id") or response.headers.get("x-oss-request-id")
    try:
        data = response.json()
    except ValueError as ex:
        raise DashScopeError(
            response.status_code, "InvalidJSONResponse", response.text[:500], request_id
        ) from ex

    if not isinstance(data, dict):
        raise TypeError("DashScope returned invalid JSON: expected an object")
    if response.status_code != 200:
        raise DashScopeError(
            response.status_code,
            data.get("code"),
            data.get("message") or response.text[:500],
            data.get("request_id") or request_id,
        )
    return data


def download_dashscope_result(
    url: str,
    request_id: str | None,
    timeout: tuple[int, int],
    retry_backoffs: tuple[int, ...] = (),
) -> requests.Response:
    """Download a signed result without including the temporary URL in errors."""
    for delay in (0, *retry_backoffs):
        if delay:
            time.sleep(delay)
        try:
            response = requests.get(url, timeout=timeout)
        except (requests.Timeout, requests.ConnectionError) as ex:
            # Preserve the type so the SDK can classify transport failures.
            error = type(ex)(
                f"DashScope download failed ({type(ex).__name__}, request_id: {request_id})"
            )
            continue
        except requests.RequestException as ex:
            raise ValueError(
                f"DashScope download failed ({type(ex).__name__}, request_id: {request_id})"
            ) from None
        if response.status_code == 200:
            return response
        error = ValueError(
            f"DashScope download failed (status: {response.status_code}, request_id: {request_id})"
        )
        if response.status_code < 500:
            break
    raise error


class DashScopeErrorMixin:
    """Classify service errors after the model has handled cases such as silent audio."""

    def _transform_invoke_error(self, error: Exception) -> InvokeError:
        if isinstance(error, InvokeError):
            return error
        if isinstance(error, DashScopeError):
            status = error.status
            if status == 429:
                return InvokeRateLimitError(str(error))
            if status in (401, 403):
                return InvokeAuthorizationError(str(error))
            if isinstance(status, int) and 400 <= status < 500:
                return InvokeBadRequestError(str(error))
            if isinstance(status, int) and 500 <= status < 600:
                return InvokeServerUnavailableError(str(error))
            # WebSocket and asynchronous tasks can fail without an HTTP status.
            if error.code in ("InvalidApiKey", "AccessDenied"):
                return InvokeAuthorizationError(str(error))
            if str(error.code).split(".", 1)[0] == "Throttling":
                return InvokeRateLimitError(str(error))
        return super()._transform_invoke_error(error)


class _CommonTongyi(DashScopeErrorMixin):
    @staticmethod
    def _to_credential_kwargs(credentials: dict) -> dict:
        credentials_kwargs = {
            "dashscope_api_key": credentials["dashscope_api_key"],
        }

        return credentials_kwargs

    @property
    def _invoke_error_mapping(self) -> dict[type[InvokeError], list[type[Exception]]]:
        """
        Map model invoke error to unified error
        The key is the error type thrown to the caller
        The value is the error type thrown by the model,
        which needs to be converted into a unified error type for the caller.

        :return: Invoke error mapping
        """
        return {
            InvokeConnectionError: [
                RequestFailure,
                # The DashScope SDK lets transport-level failures propagate unwrapped.
                requests.exceptions.ConnectionError,
                requests.exceptions.Timeout,
            ],
            InvokeServerUnavailableError: [
                ServiceUnavailableError,
            ],
            InvokeRateLimitError: [],
            InvokeAuthorizationError: [
                AuthenticationError,
            ],
            InvokeBadRequestError: [
                InvalidParameter,
                UnsupportedModel,
                UnsupportedHTTPMethod,
            ],
        }
