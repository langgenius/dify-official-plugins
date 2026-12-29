import json
from ipaddress import ip_address
from typing import Annotated, Any, Literal, Self
from urllib.parse import urlsplit

from pydantic import (
    AnyHttpUrl,
    BaseModel,
    BeforeValidator,
    Field,
    JsonValue,
    StrictBool,
    StrictInt,
    StringConstraints,
    field_validator,
    model_validator,
)


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Duplicate JSON key")
    return obj


def decode_json(raw: str | bytearray) -> Any:
    value = json.loads(raw, object_pairs_hook=_unique_object)
    # Reject non-finite numbers and unpaired surrogates before Dify serializes them.
    json.dumps(value, allow_nan=False, ensure_ascii=False).encode()
    return value


def _reject_boolean(value: Any) -> Any:
    if isinstance(value, bool):
        raise ValueError("Expected an integer")
    return value


Count = Annotated[int, BeforeValidator(_reject_boolean), Field(ge=1)]
DomainName = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[a-z][a-z0-9_]*$")]


class Request(BaseModel, extra="forbid", hide_input_in_errors=True):
    @model_validator(mode="before")
    @classmethod
    def omit_blank_fields(cls, values: dict[str, Any]) -> dict[str, Any]:
        # Dify may send empty strings for optional form fields.
        return {
            name: value.strip() if isinstance(value, str) else value
            for name, value in values.items()
            if value is not None and not (isinstance(value, str) and not value.strip())
        }


class SearchRequest(Request):
    query: str = Field(min_length=1, max_length=8000)
    max_results: Count = Field(default=5, le=10)
    zone: Literal["cn", "intl"] | None = None
    language: str | None = Field(default=None, max_length=64)
    output_format: Literal["json", "markdown"] = Field(default="json", serialization_alias="format")

    @field_validator("zone", mode="before")
    @classmethod
    def default_zone(cls, value: str) -> str | None:
        return None if value == "auto" else value


class VerticalSearchRequest(SearchRequest):
    tag: str = Field(pattern=r"^[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*$", max_length=128)
    params_json: dict[str, JsonValue] | None = Field(default=None, serialization_alias="params")

    @field_validator("params_json", mode="before")
    @classmethod
    def parse_params(cls, value: str) -> dict[str, JsonValue]:
        if not isinstance(value, str) or len(value.encode()) > 16 * 1024:
            raise ValueError("Expected a JSON object string of at most 16 KiB")
        try:
            obj = decode_json(value)
        except (ValueError, RecursionError):
            raise ValueError("Invalid JSON or duplicate parameter name") from None
        if not isinstance(obj, dict):
            raise ValueError("Expected a JSON object")
        return obj


class DiscoverRequest(Request):
    domains: list[DomainName] = Field(default_factory=list)

    @field_validator("domains", mode="before")
    @classmethod
    def split_domains(cls, value: str) -> list[str]:
        if not isinstance(value, str):
            raise ValueError("Expected comma-separated domain names")
        return value.split(",")


class ExtractRequest(Request):
    url: str = Field(max_length=8192)
    max_chars: Count = Field(default=50000, le=50000, exclude=True)

    @field_validator("url")
    @classmethod
    def public_url(cls, value: str) -> str:
        if "\\" in value or any(c.isspace() or not c.isprintable() for c in value):
            raise ValueError("Invalid URL")
        parts = urlsplit(value)
        if not parts.hostname or parts.username is not None or parts.port == 0:
            raise ValueError("Expected an HTTP(S) URL without credentials")
        # AnyHttpUrl normalizes IDNs and abbreviated or hexadecimal IPv4 addresses.
        host = (AnyHttpUrl(value).host or "").strip("[]").rstrip(".")
        try:
            address = ip_address(host)
        except ValueError:
            if "." not in host or host.endswith((".localhost", ".local")):
                raise ValueError("Expected a public hostname") from None
        else:
            if not address.is_global or address.is_multicast or address.is_reserved:
                raise ValueError("Expected a public IP address")
        return value.partition("#")[0]

    @model_validator(mode="after")
    def check_body_size(self) -> Self:
        if len(self.model_dump_json().encode()) > 16 * 1024:
            raise ValueError("Extraction request exceeds 16 KiB")
        return self


class SearchResult(BaseModel, extra="allow"):
    title: str
    url: AnyHttpUrl
    snippet: str | None = None
    content: str | None = None
    published_at: str | None = None
    metadata: JsonValue = None


class SearchMetadata(BaseModel, extra="allow"):
    total_results: StrictInt = Field(ge=0)
    search_time_ms: StrictInt = Field(ge=0)


class SearchData(BaseModel):
    results: list[SearchResult]
    metadata: SearchMetadata


class DomainSummary(BaseModel):
    domain: str
    description: str
    sub_domain_count: StrictInt = Field(ge=0)


class Parameter(BaseModel, extra="allow"):
    description: str
    required: StrictBool
    sort_order: StrictInt | None = None


class SubDomain(BaseModel):
    sub_domain: str
    description: str
    params: dict[str, Parameter] = Field(default_factory=dict)


class DomainDetails(BaseModel):
    domain: str
    description: str
    sub_domains: list[SubDomain]


class Directory[T](BaseModel):
    domains: list[T]
    topology_generation: str | None = None
    topology_version: StrictInt | None = None
    billing_contract_version: StrictInt | None = None


class ExtractData(BaseModel):
    url: AnyHttpUrl
    title: str
    content: str
