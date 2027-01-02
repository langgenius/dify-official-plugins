import time
from decimal import Decimal
from typing import Optional
from urllib.parse import urlparse

import requests
from dify_plugin.entities import I18nObject
from dify_plugin.entities.model import (
    EmbeddingInputType,
    FetchFrom,
    ModelPropertyKey,
    ModelType,
    PriceConfig,
    PriceType,
)
from dify_plugin.entities.model.schema import AIModelEntity
from dify_plugin.entities.model.text_embedding import (
    EmbeddingUsage,
    TextEmbeddingResult,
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
from dify_plugin.interfaces.model.text_embedding_model import TextEmbeddingModel

from models.common import (
    AI_API_HOST,
    INPUT_TYPE_MODELS,
    INTEGRATE_BASE_URL,
    INTEGRATE_HOST,
    body_snippet,
    check_model_in_catalog,
    require_https_for_public_nvidia,
    resolve_embedding_url,
)

REQUEST_TIMEOUT = (10, 300)


class NvidiaTextEmbeddingModel(TextEmbeddingModel):
    """
    Model class for Nvidia text embedding model.

    Models are served from different hosts depending on the model family
    (NVIDIA-vendor models via the integrate API, partner models via their
    retrieval endpoints); ``models.common.resolve_embedding_url`` encodes
    the verified mapping plus derivation for custom models.
    """

    def _invoke(
        self,
        model: str,
        credentials: dict,
        texts: list[str],
        user: Optional[str] = None,
        input_type: EmbeddingInputType = EmbeddingInputType.DOCUMENT,
    ) -> TextEmbeddingResult:
        if not texts:
            return TextEmbeddingResult(
                model=model,
                embeddings=[],
                usage=self._calc_response_usage(
                    model=model, credentials=credentials, tokens=0
                ),
            )

        api_key = credentials.get("api_key")
        if isinstance(api_key, str):
            api_key = api_key.strip()
        if not api_key:
            raise InvokeAuthorizationError("api_key is required")

        url = resolve_embedding_url(model, credentials)
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        send_input_type = model in INPUT_TYPE_MODELS
        response = self._post_embeddings(
            url, headers, model, texts, input_type, send_input_type=send_input_type
        )

        # input_type support varies per model: some reject the field, others
        # require it. When the API complains about the field either way,
        # retry once with the opposite choice.
        if (
            response.status_code == 400
            and "input_type" in (response.text or "").lower()
        ):
            response = self._post_embeddings(
                url,
                headers,
                model,
                texts,
                input_type,
                send_input_type=not send_input_type,
            )

        if response.status_code != requests.codes.ok:
            self._raise_for_status(response)

        try:
            payload = response.json()
            items = payload["data"]
            if all(isinstance(item.get("index"), int) for item in items):
                items = sorted(items, key=lambda item: item["index"])
            embeddings = [
                [float(value) for value in item["embedding"]] for item in items
            ]
        except Exception as ex:
            raise InvokeServerUnavailableError(
                f"Failed to parse embeddings response: {ex} with text: {body_snippet(response)}"
            ) from ex
        if len(embeddings) != len(texts):
            raise InvokeServerUnavailableError(
                f"Embedding count mismatch for model '{model}': "
                f"expected {len(texts)}, got {len(embeddings)}"
            )

        usage = payload.get("usage") if isinstance(payload, dict) else None
        total_tokens = usage.get("total_tokens") if isinstance(usage, dict) else None
        if not isinstance(total_tokens, int) or total_tokens < 0:
            total_tokens = sum(self._get_num_tokens_by_gpt2(text) for text in texts)

        return TextEmbeddingResult(
            model=model,
            embeddings=embeddings,
            usage=self._calc_response_usage(
                model=model, credentials=credentials, tokens=total_tokens
            ),
        )

    def _post_embeddings(
        self,
        url: str,
        headers: dict,
        model: str,
        texts: list[str],
        input_type: EmbeddingInputType,
        send_input_type: bool,
    ) -> requests.Response:
        data: dict = {
            "model": model,
            "input": texts,
            "encoding_format": "float",
            "truncate": "END",
        }
        if send_input_type:
            data["input_type"] = (
                "query" if input_type == EmbeddingInputType.QUERY else "passage"
            )
        try:
            return requests.post(
                url, headers=headers, json=data, timeout=REQUEST_TIMEOUT
            )
        except requests.RequestException as ex:
            raise InvokeConnectionError(str(ex)) from ex

    def _raise_for_status(self, response: requests.Response) -> None:
        message = (
            f"Embeddings request failed with status code {response.status_code}: "
            f"{body_snippet(response)}"
        )
        if response.status_code in (401, 403):
            raise InvokeAuthorizationError(message)
        if response.status_code == 429:
            raise InvokeRateLimitError(message)
        if 500 <= response.status_code < 600:
            raise InvokeServerUnavailableError(message)
        raise InvokeBadRequestError(message)

    def get_num_tokens(
        self, model: str, credentials: dict, texts: list[str]
    ) -> list[int]:
        return [self._get_num_tokens_by_gpt2(text) for text in texts]

    def validate_credentials(self, model: str, credentials: dict) -> None:
        # Hard/soft catalog classification follows the resolved inference
        # route (explicit override / curated cloud endpoint / derivation),
        # while the catalog lookup itself always targets the public
        # integrate catalog.
        resolved_url = resolve_embedding_url(model, credentials)
        require_https_for_public_nvidia(resolved_url)
        hard_fail = urlparse(resolved_url).hostname in (INTEGRATE_HOST, AI_API_HOST)
        check_model_in_catalog(
            model,
            INTEGRATE_BASE_URL,
            api_key=credentials.get("api_key"),
            hard_fail=hard_fail,
        )
        try:
            self._invoke(
                model=model,
                credentials=credentials,
                texts=["ping"],
                input_type=EmbeddingInputType.DOCUMENT,
            )
        except InvokeError as ex:
            raise CredentialsValidateFailedError(str(ex)) from ex

    def get_customizable_model_schema(
        self, model: str, credentials: dict
    ) -> AIModelEntity:
        try:
            context_size = int(credentials.get("context_size") or 512)
        except (TypeError, ValueError):
            context_size = 512
        return AIModelEntity(
            model=model,
            label=I18nObject(en_us=model),
            model_type=ModelType.TEXT_EMBEDDING,
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            model_properties={
                ModelPropertyKey.CONTEXT_SIZE: context_size,
                ModelPropertyKey.MAX_CHUNKS: 1,
            },
            parameter_rules=[],
            pricing=PriceConfig(
                input=Decimal(credentials.get("input_price", 0)),
                unit=Decimal(credentials.get("unit", 0)),
                currency=credentials.get("currency", "USD"),
            ),
        )

    @property
    def _invoke_error_mapping(self) -> dict[type[InvokeError], list[type[Exception]]]:
        return {
            InvokeConnectionError: [InvokeConnectionError],
            InvokeServerUnavailableError: [InvokeServerUnavailableError],
            InvokeRateLimitError: [InvokeRateLimitError],
            InvokeAuthorizationError: [InvokeAuthorizationError],
            InvokeBadRequestError: [InvokeBadRequestError, KeyError],
        }

    def _calc_response_usage(
        self, model: str, credentials: dict, tokens: int
    ) -> EmbeddingUsage:
        input_price_info = self.get_price(
            model=model,
            credentials=credentials,
            price_type=PriceType.INPUT,
            tokens=tokens,
        )
        return EmbeddingUsage(
            tokens=tokens,
            total_tokens=tokens,
            unit_price=input_price_info.unit_price,
            price_unit=input_price_info.unit,
            total_price=input_price_info.total_amount,
            currency=input_price_info.currency,
            latency=time.perf_counter() - self.started_at,
        )
