import re
from typing import Any

import httpx
from pydantic import BaseModel, ValidationError

from tools._models import (
    Directory,
    DomainDetails,
    DomainSummary,
    ExtractData,
    ExtractRequest,
    SearchData,
    SearchRequest,
    decode_json,
)

API_URL = "https://api.anysearch.com/v1"
HTTP_ERRORS = {
    400: "Check the request parameters and current source definitions.",
    401: "Invalid AnySearch API key.",
    402: "AnySearch quota exhausted.",
    403: "AnySearch denied access.",
    429: "AnySearch rate limit reached. Try again later.",
}


class AnySearchError(ValueError):
    pass


class AnySearchClient:
    def __init__(self, credentials: dict[str, Any]) -> None:
        key = credentials.get("api_key")
        if key is None:
            key = ""
        if (
            not isinstance(key, str)
            or not key.isascii()
            or not key.isprintable()
            or " " in key.strip()
        ):
            raise AnySearchError("Invalid AnySearch API key format.")
        self.api_key = key.strip()

    def _identifier(self, value: object) -> str:
        if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", value):
            return ""
        if self.api_key and self.api_key in value:
            return ""
        return value

    def _request[T: BaseModel](
        self,
        method: str,
        path: str,
        model: type[T],
        *,
        body: BaseModel | None = None,
        params: dict[str, list[str]] | None = None,
    ) -> tuple[str, T]:
        headers = {"Accept": "application/json", "User-Agent": "dify-anysearch/0.1.0"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        payload = body.model_dump(mode="json", by_alias=True, exclude_none=True) if body else None
        try:
            with httpx.stream(
                method,
                API_URL + path,
                headers=headers,
                trust_env=False,
                json=payload,
                params=params,
                timeout=httpx.Timeout(30, connect=10),
            ) as response:
                raw = bytearray()
                for chunk in response.iter_bytes():
                    if len(raw) + len(chunk) > 2 * 1024 * 1024:
                        raise AnySearchError("AnySearch response exceeds 2 MiB.")
                    raw.extend(chunk)
        except httpx.TimeoutException:
            raise AnySearchError("AnySearch request timed out.") from None
        except httpx.RequestError:
            raise AnySearchError("Could not connect to AnySearch.") from None

        request_id, data = self._decode(response, raw)
        try:
            return request_id, model.model_validate(data)
        except ValidationError:
            raise AnySearchError(f"Unexpected AnySearch response for {path}.") from None

    def _decode(self, response: httpx.Response, raw: bytearray) -> tuple[str, Any]:
        try:
            payload = decode_json(raw)
        except (ValueError, RecursionError):
            if response.is_success:
                raise AnySearchError("AnySearch returned invalid JSON.") from None
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        data = payload.get("data")
        code = payload.get("code")
        if response.is_success and type(code) is not int:
            raise AnySearchError("Invalid AnySearch response code.")
        request_id = (
            self._identifier(payload.get("request_id"))
            or self._identifier(data.get("request_id") if isinstance(data, dict) else None)
            or self._identifier(response.headers.get("X-Request-ID", "").rpartition(",")[2].strip())
        )
        # Error bodies can include account details. Only expose diagnostic identifiers.
        if not response.is_success or code != 0:
            status = response.status_code
            message = HTTP_ERRORS.get(status, "AnySearch request failed.")
            details = [f"HTTP {status}"]
            if type(code) is int:
                details.append(f"code {code}")
            if error_code := self._identifier(payload.get("error_code")):
                details.append(error_code)
            if request_id:
                details.append(f"request ID {request_id}")
            raise AnySearchError(f"{message} ({', '.join(details)})")
        return request_id, data

    def search(self, request: SearchRequest) -> tuple[str, SearchData]:
        return self._request("POST", "/search", SearchData, body=request)

    def get_domains(self) -> tuple[str, Directory[DomainSummary]]:
        return self._request("GET", "/domains", Directory[DomainSummary])

    def get_sub_domains(self, domains: list[str]) -> tuple[str, Directory[DomainDetails]]:
        return self._request(
            "GET", "/sub-domains", Directory[DomainDetails], params={"domain": domains}
        )

    def extract(self, request: ExtractRequest) -> tuple[str, ExtractData]:
        return self._request("POST", "/extract", ExtractData, body=request)
