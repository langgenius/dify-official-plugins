import base64
import time
from collections.abc import Iterator, Mapping
from typing import Union

import numpy as np
from dify_plugin.entities.model import EmbeddingInputType, PriceType
from dify_plugin.entities.model.text_embedding import (
    EmbeddingUsage,
    TextEmbeddingResult,
)
from dify_plugin.errors.model import CredentialsValidateFailedError
from dify_plugin.interfaces.model.text_embedding_model import TextEmbeddingModel
from openai import OpenAI

from .._common import _CommonUpstage


class UpstageTextEmbeddingModel(_CommonUpstage, TextEmbeddingModel):
    """
    Model class for Upstage text embedding model.
    """

    def _chunks(self, text: str, limit: int) -> Iterator[tuple[str, int]]:
        # Upstage accepts a batch of strings. Split on character boundaries
        # so a multibyte character never spans two chunks.
        count = len(self._tokenizer.encode(text, add_special_tokens=False))
        if count <= limit:
            yield text, count
            return
        if len(text) <= 1:
            raise ValueError("A single character exceeds the embedding context limit")
        middle = len(text) // 2
        yield from self._chunks(text[:middle], limit)
        yield from self._chunks(text[middle:], limit)

    def _invoke(
        self,
        model: str,
        credentials: dict,
        texts: list[str],
        user: str | None = None,
        input_type: EmbeddingInputType = EmbeddingInputType.DOCUMENT,
    ) -> TextEmbeddingResult:
        """
        Invoke text embedding model

        :param model: model name
        :param credentials: model credentials
        :param texts: texts to embed
        :param user: unique user id
        :param input_type: input type
        :return: embeddings result
        """

        credentials_kwargs = self._to_credential_kwargs(credentials)
        client = OpenAI(**credentials_kwargs)

        extra_model_kwargs = {}
        if user:
            extra_model_kwargs["user"] = user
        extra_model_kwargs["encoding_format"] = "base64"

        context_size = self._get_context_size(model, credentials)
        max_chunks = self._get_max_chunks(model, credentials)

        chunks = []
        weights: list[list[int]] = [[] for _ in texts]
        for i, text in enumerate(texts):
            for chunk, count in self._chunks(text, context_size):
                chunks.append(chunk)
                weights[i].append(count)

        used_tokens = 0
        batched_embeddings = []
        for i in range(0, len(chunks), max_chunks):
            batch, tokens = self._embedding_invoke(
                model=model,
                client=client,
                texts=chunks[i : i + max_chunks],
                extra_model_kwargs=extra_model_kwargs,
            )
            used_tokens += tokens
            batched_embeddings.extend(batch)

        embeddings = []
        start = 0
        for counts in weights:
            end = start + len(counts)
            vectors = batched_embeddings[start:end]
            average = np.average(vectors, axis=0, weights=counts if sum(counts) else None)
            norm = np.linalg.norm(average)
            if not norm or not np.isfinite(norm):
                raise ValueError("Cannot normalize an invalid Upstage embedding")
            embeddings.append((average / norm).tolist())
            start = end

        usage = self._calc_response_usage(
            model=model, credentials=credentials, tokens=used_tokens
        )

        return TextEmbeddingResult(embeddings=embeddings, usage=usage, model=model)

    def get_num_tokens(
        self, model: str, credentials: dict, texts: list[str]
    ) -> list[int]:
        return [len(self._tokenizer.encode(text)) for text in texts]

    def validate_credentials(self, model: str, credentials: Mapping) -> None:
        """
        Validate model credentials

        :param model: model name
        :param credentials: model credentials
        :return:
        """
        try:
            # transform credentials to kwargs for model instance
            credentials_kwargs = self._to_credential_kwargs(credentials)
            client = OpenAI(**credentials_kwargs)

            # call embedding model
            self._embedding_invoke(
                model=model, client=client, texts=["ping"], extra_model_kwargs={}
            )
        except Exception as ex:
            raise CredentialsValidateFailedError(str(ex))

    def _embedding_invoke(
        self,
        model: str,
        client: OpenAI,
        texts: Union[list[str], str],
        extra_model_kwargs: dict,
    ) -> tuple[list[list[float]], int]:
        """
        Invoke embedding model
        :param model: model name
        :param client: model client
        :param texts: texts to embed
        :param extra_model_kwargs: extra model kwargs
        :return: embeddings and used tokens
        """
        response = client.embeddings.create(
            model=model, input=texts, **extra_model_kwargs
        )

        if (
            "encoding_format" in extra_model_kwargs
            and extra_model_kwargs["encoding_format"] == "base64"
        ):
            return (
                [
                    list(
                        np.frombuffer(
                            base64.b64decode(embedding.embedding), dtype=np.float32
                        )
                    )
                    for embedding in response.data
                ],
                response.usage.total_tokens,
            )

        return [data.embedding for data in response.data], response.usage.total_tokens

    def _calc_response_usage(
        self, model: str, credentials: dict, tokens: int
    ) -> EmbeddingUsage:
        """
        Calculate response usage

        :param model: model name
        :param credentials: model credentials
        :param tokens: input tokens
        :return: usage
        """
        input_price_info = self.get_price(
            model=model,
            credentials=credentials,
            tokens=tokens,
            price_type=PriceType.INPUT,
        )

        usage = EmbeddingUsage(
            tokens=tokens,
            total_tokens=tokens,
            unit_price=input_price_info.unit_price,
            price_unit=input_price_info.unit,
            total_price=input_price_info.total_amount,
            currency=input_price_info.currency,
            latency=time.perf_counter() - self.started_at,
        )

        return usage
