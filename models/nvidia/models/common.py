"""Shared NVIDIA API catalog helpers for the API Catalog plugin.

The catalog at ``GET {integrate}/v1/models`` is public and global (it does not
proof a specific API key and carries sparse metadata: most entries only have
``id``/``owned_by``). These helpers therefore treat it as advisory: failures
are soft except for the hard check against the Build catalog itself, and
per-model configuration is only synthesized from fields the catalog actually
provides.
"""

import difflib
import logging
from urllib.parse import urlparse

import requests
from dify_plugin.errors.model import CredentialsValidateFailedError

logger = logging.getLogger(__name__)

INTEGRATE_BASE_URL = "https://integrate.api.nvidia.com/v1"
AI_API_BASE_URL = "https://ai.api.nvidia.com/v1"
INTEGRATE_HOST = "integrate.api.nvidia.com"
AI_API_HOST = "ai.api.nvidia.com"
CATALOG_TIMEOUT = (5, 10)
BODY_SNIPPET_LIMIT = 500

# Chat-capable models confirmed live in the NVIDIA API catalog when this
# plugin version was published. Used only as an ordered preference for the
# provider-validation ping; candidates are intersected with the live
# catalog and failures fall through to the next candidate.
PING_PREFERENCE_MODELS = [
    "qwen/qwen4-35b-a3b",
    "moonshotai/kimi-k3.1-pro",
    "z-ai/glm-5.3-flash",
    "nvidia/nemotron-3-ultra-550b-a55b",
    "google/gemma-3-12b-it",
]

# Substrings that mark catalog entries which are not plain chat models.
_NON_CHAT_SUBSTRINGS = (
    "embed",
    "rerank",
    "detect",
    "decision",
    "calibration",
    "pii",
    "clip",
    "guard",
)

# Verified rerank endpoints (docs.api.nvidia.com NIM reference, 2026-12).
# Key: model id. Value: full reranking URL.
RERANK_ENDPOINTS = {
    "nvidia/llama-3.2-nv-rerankqa-1b-v1": (
        "https://ai.api.nvidia.com/v1/retrieval/nvidia/llama-3_2-nv-rerankqa-1b-v1/reranking"
    ),
    "nvidia/llama-3.2-nv-rerankqa-1b-v2": (
        "https://ai.api.nvidia.com/v1/retrieval/nvidia/llama-3_2-nv-rerankqa-1b-v2/reranking"
    ),
    "nvidia/llama-nemotron-rerank-1b-v2": (
        "https://ai.api.nvidia.com/v1/retrieval/nvidia/llama-nemotron-rerank-1b-v2/reranking"
    ),
}

# Verified embeddings endpoints (docs.api.nvidia.com NIM reference, 2026-12).
# Key: model id. Value: full embeddings URL.
EMBEDDING_ENDPOINTS = {
    "snowflake/arctic-embed-l": (
        "https://ai.api.nvidia.com/v1/retrieval/snowflake/arctic-embed-l/embeddings"
    ),
}

# Models documented to operate in passage/query mode via ``input_type``.
# Sending ``input_type`` to models outside this set risks a 400, so the
# embeddings invoke only sends it for these (with a retry-without fallback).
INPUT_TYPE_MODELS = frozenset(
    {
        "NV-Embed-QA",
        "snowflake/arctic-embed-l",
        "nvidia/llama-3.2-nemoretriever-300m-embed-v2",
        "nvidia/llama-3.2-nemoretriever-1b-vlm-embed-v1",
        "nvidia/llama-nemotron-embed-vl-1b-v2",
        "nvidia/nv-embedqa-e5-v5",
    }
)


def strip_endpoint_url(url: str | None) -> str:
    return (url or "").strip().rstrip("/")


def _canonical_hostname(url: str | None) -> str:
    try:
        return (urlparse(url or "").hostname or "").rstrip(".")
    except ValueError:
        return ""


def is_integrate_endpoint(url: str | None) -> bool:
    return _canonical_hostname(url) == INTEGRATE_HOST


def is_public_nvidia_url(url: str | None) -> bool:
    hostname = _canonical_hostname(url)
    return hostname == "nvidia.com" or hostname.endswith(".nvidia.com")


def require_https_for_public_nvidia(url: str | None) -> None:
    """Bearer keys must never be sent to public NVIDIA hosts over HTTP.

    Plain HTTP remains allowed for explicitly self-hosted endpoints
    (localhost/private NIMs), which are the caller's own infrastructure.
    """
    if is_public_nvidia_url(url) and urlparse(url or "").scheme != "https":
        raise CredentialsValidateFailedError(
            f"Refusing to send the API key over cleartext HTTP to public "
            f"NVIDIA endpoint '{url}'; use https:// or a self-hosted endpoint"
        )


def body_snippet(response: requests.Response) -> str:
    try:
        return (response.text or "")[:BODY_SNIPPET_LIMIT]
    except Exception:  # noqa: BLE001 - snippet is diagnostic only
        return ""


def fetch_catalog(
    api_key: str | None = None,
    endpoint_url: str = INTEGRATE_BASE_URL,
) -> dict[str, dict] | None:
    """Fetch the model catalog, keyed by model id.

    Soft by contract: returns ``None`` on any network/HTTP/payload problem.
    Callers that must distinguish an auth failure (provider validation)
    perform their own authenticated request instead of using this helper.
    """
    headers = {"Accept": "application/json"}
    if api_key:
        # Never send the bearer key over cleartext to a public NVIDIA host
        # (e.g. a schema query carrying an http:// endpoint). The catalog
        # is public, so fetching without Authorization loses nothing.
        if (
            is_public_nvidia_url(endpoint_url)
            and urlparse(endpoint_url).scheme != "https"
        ):
            logger.warning(
                "Refusing to send API key over cleartext HTTP to %s; "
                "fetching catalog without Authorization",
                endpoint_url,
            )
        else:
            headers["Authorization"] = f"Bearer {api_key}"
    try:
        response = requests.get(
            f"{strip_endpoint_url(endpoint_url)}/models",
            headers=headers,
            timeout=CATALOG_TIMEOUT,
            allow_redirects=False,
        )
    except requests.RequestException as ex:
        logger.warning("NVIDIA catalog check skipped: %s", ex)
        return None
    if response.status_code != requests.codes.ok:
        logger.warning("NVIDIA catalog check skipped (status %s)", response.status_code)
        return None
    try:
        payload = response.json()
    except ValueError:
        logger.warning("NVIDIA catalog check skipped, invalid JSON")
        return None
    items = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(items, list) or not items:
        logger.warning("NVIDIA catalog check skipped, no model list")
        return None
    catalog: dict[str, dict] = {}
    for item in items:
        if (
            isinstance(item, dict)
            and isinstance(item.get("id"), str)
            and item["id"].strip()
        ):
            catalog[item["id"]] = item
    return catalog or None


def check_model_in_catalog(
    model: str,
    endpoint_url: str,
    api_key: str | None = None,
    hard_fail: bool = True,
) -> dict | None:
    """Return the catalog entry for ``model`` when present.

    Hard-fails with typo suggestions only when ``hard_fail`` is set (the
    NVIDIA Build catalog); other endpoints degrade to a warning because
    self-hosted NIMs may not expose a model list at all.
    """
    catalog = fetch_catalog(api_key=api_key, endpoint_url=endpoint_url)
    if catalog is None:
        return None
    entry = catalog.get(model)
    if entry is not None:
        return entry
    suggestions = difflib.get_close_matches(model, sorted(catalog), n=3)
    if hard_fail:
        message = (
            f"Model '{model}' was not found in the model list served by {endpoint_url}"
        )
        if suggestions:
            message += f". Did you mean: {', '.join(suggestions)}?"
        raise CredentialsValidateFailedError(message)
    logger.warning(
        "NVIDIA model '%s' not listed by %s%s; continuing (ping will decide)",
        model,
        endpoint_url,
        f" (did you mean: {', '.join(suggestions)}?)" if suggestions else "",
    )
    return None


def ping_candidate_models(catalog: dict[str, dict] | None) -> list[str]:
    """Ordered chat ping candidates for provider validation."""
    candidates: list[str] = []
    if catalog:
        candidates.extend(m for m in PING_PREFERENCE_MODELS if m in catalog)
        for model_id in catalog:
            lowered = model_id.lower()
            if any(fragment in lowered for fragment in _NON_CHAT_SUBSTRINGS):
                continue
            candidates.append(model_id)
    else:
        candidates.extend(PING_PREFERENCE_MODELS)
    seen: set[str] = set()
    unique: list[str] = []
    for candidate in candidates:
        if candidate not in seen:
            seen.add(candidate)
            unique.append(candidate)
    if not unique:
        unique = list(PING_PREFERENCE_MODELS)
    # Cap at 2: each ping can wait on free-tier queueing, and validation
    # must stay bounded (see provider budget).
    return unique[:2]


def _slugify_model_id(model: str) -> tuple[str, str]:
    """Split ``org/rest`` and slugify the rest (``.``→``_``, ``/``→``-``)."""
    org, separator, rest = model.partition("/")
    if not separator:
        org, rest = "nvidia", model
    return org, rest.replace(".", "_").replace("/", "-")


def derive_rerank_url(
    model: str, base_url: str = AI_API_BASE_URL, use_curated: bool = True
) -> str:
    if use_curated and model in RERANK_ENDPOINTS:
        return RERANK_ENDPOINTS[model]
    org, slug = _slugify_model_id(model)
    return f"{strip_endpoint_url(base_url)}/retrieval/{org}/{slug}/reranking"


def resolve_rerank_url(model: str, credentials: dict) -> str:
    """Full rerank URL: explicit override → curated map → derivation.

    An explicit override always wins over the curated map — otherwise a
    self-hosted rerank endpoint would be silently bypassed in favour of
    the public NVIDIA cloud for curated models.
    """
    override = strip_endpoint_url(credentials.get("rerank_endpoint_url"))
    if override:
        if override.endswith(("/reranking", "/ranking")):
            return override
        return derive_rerank_url(model, base_url=override, use_curated=False)
    return derive_rerank_url(model)


def resolve_embedding_url(model: str, credentials: dict) -> str:
    """Full embeddings URL: explicit override → custom endpoint → curated
    map → derivation.

    A user-configured non-integrate ``endpoint_url`` (self-hosted NIM or
    proxy) takes precedence over curated cloud endpoints so requests are
    never silently routed to the public API.
    """
    override = strip_endpoint_url(credentials.get("embedding_endpoint_url"))
    if override:
        return override
    endpoint_url = strip_endpoint_url(credentials.get("endpoint_url"))
    if endpoint_url and not is_integrate_endpoint(endpoint_url):
        return f"{endpoint_url}/embeddings"
    if model in EMBEDDING_ENDPOINTS:
        return EMBEDDING_ENDPOINTS[model]
    org, slug = _slugify_model_id(model)
    if org == "nvidia":
        return f"{endpoint_url or INTEGRATE_BASE_URL}/embeddings"
    return f"{AI_API_BASE_URL}/retrieval/{org}/{slug}/embeddings"
