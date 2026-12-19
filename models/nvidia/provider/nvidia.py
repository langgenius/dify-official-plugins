import logging
import time

import requests
from dify_plugin import ModelProvider
from dify_plugin.errors.model import CredentialsValidateFailedError

from models.common import (
    INTEGRATE_BASE_URL,
    body_snippet,
    ping_candidate_models,
)

logger = logging.getLogger(__name__)

# NVIDIA Build chat endpoints can queue free-tier requests for well over
# 30s before responding (observed: 3 x 30s read timeouts from a VM, while
# an invalid key is rejected in <1s). Allow a realistic scheduling window
# per ping, bounded by an overall validation budget so the UI never hangs
# unboundedly.
PING_CONNECT_TIMEOUT = 10
PING_READ_TIMEOUT = 120
VALIDATION_BUDGET_SECONDS = 150

# Fast auth probe: a small embedding model answers in well under a second
# for rejected keys, and embedding inference itself is cheap, so a 200 here
# proves the key without waiting on chat-model queueing. Inconclusive
# results (403 entitlement, 429, 5xx, network) fall through to chat pings.
EMBEDDING_PROBE_URL = (
    "https://ai.api.nvidia.com/v1/retrieval/snowflake/arctic-embed-l/embeddings"
)
EMBEDDING_PROBE_MODEL = "snowflake/arctic-embed-l"
EMBEDDING_PROBE_TIMEOUT = (5, 10)


class NvidiaProvider(ModelProvider):
    def validate_provider_credentials(self, credentials: dict) -> None:
        """
        Validate provider credentials.

        The public catalog (``GET /v1/models``) answers 200 without a key, so
        it cannot prove one. Validation therefore: (1) treats 401/403 from the
        authenticated catalog fetch as an invalid key, (2) fast-probes a small
        embedding model (200 proves the key in ~1s; 401 proves it invalid),
        then (3) falls back to pinging chat models chosen from the live
        catalog (never a single hardcoded model — the previous hardcoded
        ping target was retired by NVIDIA and made every key save fail
        with HTTP 410).
        """
        api_key = (credentials.get("api_key") or "").strip()
        if not api_key:
            raise CredentialsValidateFailedError("API Key is required")

        catalog = self._fetch_catalog(api_key)

        probe_outcome, probe_detail = self._probe_key_with_embeddings(api_key)
        if probe_outcome == "valid":
            return
        if probe_outcome == "invalid":
            raise CredentialsValidateFailedError(
                f"Invalid API key (embeddings probe returned 401): {probe_detail}"
            )
        candidates = ping_candidate_models(catalog)
        if not candidates:
            raise CredentialsValidateFailedError(
                "Could not determine a model to validate the API key against: "
                f"the catalog served by {INTEGRATE_BASE_URL} returned no usable models"
            )

        errors: list[str] = []
        started_at = time.monotonic()
        for model in candidates:
            remaining = VALIDATION_BUDGET_SECONDS - (time.monotonic() - started_at)
            if remaining <= 0:
                errors.append(f"[{model}] validation budget exhausted")
                break
            ok, status, detail = self._ping_model(
                model,
                api_key,
                timeout=(PING_CONNECT_TIMEOUT, min(PING_READ_TIMEOUT, remaining)),
            )
            if ok:
                return
            errors.append(f"[{model}] {detail}")
            # 401 means the key itself is invalid; 403 may only mean this
            # model is not entitled for the key, so other candidates may
            # still succeed.
            if status == 401:
                break

        raise CredentialsValidateFailedError(
            f"Credentials validation failed after attempting "
            f"{len(errors)} model(s): " + " | ".join(errors)
        )

    def _probe_key_with_embeddings(self, api_key: str) -> tuple[str, str]:
        """Return ("valid" | "invalid" | "inconclusive", detail)."""
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        }
        data = {
            "model": EMBEDDING_PROBE_MODEL,
            "input": ["ping"],
            "input_type": "passage",
            "encoding_format": "float",
            "truncate": "END",
        }
        try:
            response = requests.post(
                EMBEDDING_PROBE_URL,
                headers=headers,
                json=data,
                timeout=EMBEDDING_PROBE_TIMEOUT,
            )
        except requests.RequestException as ex:
            return "inconclusive", f"connection error: {ex}"
        if response.status_code == requests.codes.ok:
            return "valid", ""
        if response.status_code == 401:
            return "invalid", body_snippet(response)
        return (
            "inconclusive",
            f"status {response.status_code}: {body_snippet(response)}",
        )

    def _fetch_catalog(self, api_key: str) -> dict | None:
        headers = {
            "Accept": "application/json",
            "Authorization": f"Bearer {api_key}",
        }
        try:
            response = requests.get(
                f"{INTEGRATE_BASE_URL}/models",
                headers=headers,
                timeout=(5, 10),
                allow_redirects=False,
            )
        except requests.RequestException as ex:
            logger.warning("NVIDIA provider validation: catalog fetch failed: %s", ex)
            return None
        if response.status_code in (401, 403):
            raise CredentialsValidateFailedError(
                f"Invalid API key (catalog returned {response.status_code}): "
                f"{body_snippet(response)}"
            )
        if response.status_code != requests.codes.ok:
            logger.warning(
                "NVIDIA provider validation: catalog skipped (status %s)",
                response.status_code,
            )
            return None
        try:
            payload = response.json()
        except ValueError:
            return None
        items = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(items, list):
            return None
        catalog = {}
        for item in items:
            if (
                isinstance(item, dict)
                and isinstance(item.get("id"), str)
                and item["id"].strip()
            ):
                catalog[item["id"]] = item
        return catalog or None

    def _ping_model(
        self, model: str, api_key: str, timeout: tuple[float, float]
    ) -> tuple[bool, int | None, str]:
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        }
        data = {
            "model": model,
            "messages": [{"role": "user", "content": "ping"}],
            "max_tokens": 5,
        }
        try:
            response = requests.post(
                f"{INTEGRATE_BASE_URL}/chat/completions",
                headers=headers,
                json=data,
                timeout=timeout,
            )
        except requests.RequestException as ex:
            return False, None, f"connection error pinging model '{model}': {ex}"
        if response.status_code == requests.codes.ok:
            return True, response.status_code, ""
        return (
            False,
            response.status_code,
            (
                f"status {response.status_code} pinging model '{model}': "
                f"{body_snippet(response)}"
            ),
        )
