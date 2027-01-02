import logging
from math import exp
from typing import Optional

import requests
from dify_plugin.entities import I18nObject
from dify_plugin.entities.model import FetchFrom, ModelType
from dify_plugin.entities.model.schema import AIModelEntity
from dify_plugin.entities.model.rerank import RerankDocument, RerankResult
from dify_plugin.errors.model import (
    CredentialsValidateFailedError,
    InvokeAuthorizationError,
    InvokeBadRequestError,
    InvokeConnectionError,
    InvokeError,
    InvokeRateLimitError,
    InvokeServerUnavailableError,
)
from dify_plugin.interfaces.model.rerank_model import RerankModel

from models.common import (
    INTEGRATE_BASE_URL,
    body_snippet,
    check_model_in_catalog,
    require_https_for_public_nvidia,
    resolve_rerank_url,
)

logger = logging.getLogger(__name__)
REQUEST_TIMEOUT = (10, 300)


class NvidiaRerankModel(RerankModel):
    """
    Model class for NVIDIA rerank model.

    Rerank models live on per-model retrieval endpoints
    (``/v1/retrieval/{org}/{slug}/reranking``); ``models.common`` carries
    the verified endpoint map plus derivation for custom models.
    """

    def _sigmoid(self, logit: float) -> float:
        return 1 / (1 + exp(-logit))

    def _invoke(
        self,
        model: str,
        credentials: dict,
        query: str,
        docs: list[str],
        score_threshold: Optional[float] = None,
        top_n: Optional[int] = None,
        user: Optional[str] = None,
    ) -> RerankResult:
        if len(docs) == 0:
            return RerankResult(model=model, docs=[])

        api_key = credentials.get("api_key")
        if isinstance(api_key, str):
            api_key = api_key.strip()
        if not api_key:
            raise InvokeAuthorizationError("api_key is required")

        url = resolve_rerank_url(model, credentials)
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        payload = {
            "model": model,
            "query": {"text": query},
            "passages": [{"text": doc} for doc in docs],
            "truncate": "END",
        }
        try:
            response = requests.post(
                url, headers=headers, json=payload, timeout=REQUEST_TIMEOUT
            )
        except requests.RequestException as ex:
            raise InvokeConnectionError(str(ex)) from ex

        if response.status_code != requests.codes.ok:
            message = (
                f"Rerank request failed with status code {response.status_code}: "
                f"{body_snippet(response)}"
            )
            if response.status_code in (401, 403):
                raise InvokeAuthorizationError(message)
            if response.status_code == 429:
                raise InvokeRateLimitError(message)
            if 500 <= response.status_code < 600:
                raise InvokeServerUnavailableError(message)
            raise InvokeBadRequestError(message)

        try:
            results = response.json()
            rankings = results["rankings"]
        except Exception as ex:
            raise InvokeServerUnavailableError(
                f"Failed to parse rerank response: {ex} with text: {body_snippet(response)}"
            ) from ex

        rerank_documents = []
        for result in rankings:
            index = result.get("index")
            if not isinstance(index, int) or not 0 <= index < len(docs):
                logger.warning("NVIDIA rerank: skipping invalid index %r", index)
                continue
            try:
                if "logit" in result:
                    score = self._sigmoid(float(result["logit"]))
                elif "score" in result:
                    score = min(1.0, max(0.0, float(result["score"])))
                else:
                    logger.warning(
                        "NVIDIA rerank: result without logit/score: %r", result
                    )
                    continue
            except (TypeError, ValueError):
                logger.warning("NVIDIA rerank: non-numeric score in %r", result)
                continue
            if score_threshold is not None and score < score_threshold:
                continue
            rerank_documents.append(
                RerankDocument(index=index, text=docs[index], score=score)
            )

        rerank_documents.sort(key=lambda doc: doc.score, reverse=True)
        if top_n:
            rerank_documents = rerank_documents[:top_n]
        return RerankResult(model=model, docs=rerank_documents)

    def validate_credentials(self, model: str, credentials: dict) -> None:
        require_https_for_public_nvidia(resolve_rerank_url(model, credentials))
        # The integrate catalog does not list rerank models, so this check
        # is advisory only; the retrieval ping below is authoritative.
        check_model_in_catalog(
            model,
            INTEGRATE_BASE_URL,
            api_key=credentials.get("api_key"),
            hard_fail=False,
        )
        try:
            self._invoke(
                model=model,
                credentials=credentials,
                query="What is the GPU memory bandwidth of H100 SXM?",
                docs=["Example doc 1", "Example doc 2", "Example doc 3"],
            )
        except InvokeError as ex:
            raise CredentialsValidateFailedError(str(ex)) from ex

    def get_customizable_model_schema(
        self, model: str, credentials: dict
    ) -> AIModelEntity:
        return AIModelEntity(
            model=model,
            label=I18nObject(en_us=model),
            model_type=ModelType.RERANK,
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            model_properties={},
        )

    @property
    def _invoke_error_mapping(self) -> dict[type[InvokeError], list[type[Exception]]]:
        return {
            InvokeConnectionError: [InvokeConnectionError, requests.ConnectionError],
            InvokeServerUnavailableError: [
                InvokeServerUnavailableError,
                requests.HTTPError,
            ],
            InvokeRateLimitError: [InvokeRateLimitError],
            InvokeAuthorizationError: [InvokeAuthorizationError],
            InvokeBadRequestError: [InvokeBadRequestError, requests.RequestException],
        }
