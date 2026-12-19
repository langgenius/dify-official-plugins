import base64
import time
from decimal import Decimal
from typing import Optional

import tiktoken
import vertexai
from dify_plugin import TextEmbeddingModel
from dify_plugin.entities.model import (
    AIModelEntity,
    EmbeddingInputType,
    FetchFrom,
    I18nObject,
    ModelPropertyKey,
    ModelType,
    PriceConfig,
    PriceType,
)
from dify_plugin.entities.model.text_embedding import (
    EmbeddingUsage,
    MultiModalContent,
    MultiModalContentType,
    MultiModalEmbeddingResult,
    TextEmbeddingResult,
)
from dify_plugin.errors.model import CredentialsValidateFailedError, InvokeError
from google import genai
from google.genai import types
from google.oauth2 import service_account
from vertexai.vision_models import Image, MultiModalEmbeddingModel

from models.common import CommonVertexAi, decode_service_account_info

# Vertex serves gemini-embedding-001 through :predict, which accepts exactly
# one input text per request; other embedding models accept batched inputs.
EMBEDDING_BATCH_LIMITS = {"gemini-embedding-001": 1}
DEFAULT_EMBEDDING_BATCH_SIZE = 25


class VertexAiTextEmbeddingModel(CommonVertexAi, TextEmbeddingModel):
    """
    Model class for Vertex AI text embedding model.
    """

    def _invoke(
        self,
        model: str,
        credentials: dict,
        texts: list[str],
        user: Optional[str] = None,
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
        if model.startswith("multimodalembedding@"):
            result = self._invoke_multimodal(model, credentials, [MultiModalContent(content=text, content_type=MultiModalContentType.TEXT) for text in texts], user, input_type)
            return TextEmbeddingResult(embeddings=result.embeddings, usage=result.usage, model=model)
        else:
            service_account_info = decode_service_account_info(credentials)
            project_id = credentials["vertex_project_id"]
            location = credentials["vertex_location"]
            
            # Initialize GenAI client
            if service_account_info:
                SCOPES = [
                    "https://www.googleapis.com/auth/cloud-platform",
                    "https://www.googleapis.com/auth/generative-language"
                ]
                credential = service_account.Credentials.from_service_account_info(
                    service_account_info,
                    scopes=SCOPES
                )
                client = genai.Client(
                    vertexai=True,
                    project=project_id,
                    location=location,
                    credentials=credential
                )
            else:
                client = genai.Client(
                    vertexai=True,
                    project=project_id,
                    location=location
                )
            
            (embeddings_batch, embedding_used_tokens) = self._embedding_invoke(
                client=client, 
                model=model,
                texts=texts,
                input_type=input_type
            )
            usage = self._calc_response_usage(model=model, credentials=credentials, tokens=embedding_used_tokens)
            return TextEmbeddingResult(embeddings=embeddings_batch, usage=usage, model=model)

    def get_num_tokens(self, model: str, credentials: dict, texts: list[str]) -> list[int]:
        """
        Get number of tokens for given prompt messages

        :param model: model name
        :param credentials: model credentials
        :param texts: texts to embed
        :return:
        """
        if len(texts) == 0:
            return []
        try:
            enc = tiktoken.encoding_for_model(model)
        except KeyError:
            enc = tiktoken.get_encoding("cl100k_base")
        tokens = []
        for text in texts:
            tokenized_text = enc.encode(text)
            tokens.append(len(tokenized_text))
        return tokens

    def validate_credentials(self, model: str, credentials: dict) -> None:
        """
        Validate model credentials

        :param model: model name
        :param credentials: model credentials
        :return:
        """
        try:
            service_account_info = decode_service_account_info(credentials)
            project_id = credentials["vertex_project_id"]
            location = credentials["vertex_location"]
            
            # Initialize GenAI client
            if service_account_info:
                SCOPES = [
                    "https://www.googleapis.com/auth/cloud-platform",
                    "https://www.googleapis.com/auth/generative-language"
                ]
                credential = service_account.Credentials.from_service_account_info(
                    service_account_info,
                    scopes=SCOPES
                )
                client = genai.Client(
                    vertexai=True,
                    project=project_id,
                    location=location,
                    credentials=credential
                )
            else:
                client = genai.Client(
                    vertexai=True,
                    project=project_id,
                    location=location
                )
            
            # Test embedding with a simple text
            self._embedding_invoke(client=client, model=model, texts=["ping"])
        except Exception as ex:
            raise CredentialsValidateFailedError(str(ex))

    def _embedding_invoke(
        self, 
        client: genai.Client, 
        model: str,
        texts: list[str],
        input_type: EmbeddingInputType = EmbeddingInputType.DOCUMENT
    ) -> tuple[list[list[float]], int]:
        """
        Invoke embedding model

        :param client: GenAI client
        :param model: model name
        :param texts: texts to embed
        :param input_type: input type
        :return: embeddings and used tokens
        """
        # Map Dify input types to GenAI task types
        task_type_mapping = {
            EmbeddingInputType.DOCUMENT: "RETRIEVAL_DOCUMENT",
            EmbeddingInputType.QUERY: "RETRIEVAL_QUERY",
        }
        task_type = task_type_mapping.get(input_type, "RETRIEVAL_DOCUMENT")
        
        embeddings = []
        token_usage = 0

        # Batch within each model's per-request input limit. A short or
        # misaligned response must fail loudly: silently dropping texts
        # would shift every later embedding onto the wrong source text.
        batch_size = EMBEDDING_BATCH_LIMITS.get(model, DEFAULT_EMBEDDING_BATCH_SIZE)
        for start in range(0, len(texts), batch_size):
            batch = texts[start:start + batch_size]
            response = client.models.embed_content(
                model=model,
                contents=batch,
                config=types.EmbedContentConfig(
                    task_type=task_type
                )
            )

            batch_embeddings = getattr(response, "embeddings", None) or []
            if len(batch_embeddings) != len(batch):
                raise InvokeError(
                    f"Embedding model {model} returned {len(batch_embeddings)} embeddings "
                    f"for {len(batch)} texts"
                )
            embeddings.extend(embedding.values for embedding in batch_embeddings)

            # billable_character_count is a character count, not tokens; the
            # model yamls price per 1K characters, so it drives the price
            # correctly even though EmbeddingUsage labels the field "tokens".
            if response.metadata and response.metadata.billable_character_count:
                token_usage += int(response.metadata.billable_character_count)
            else:
                # Fallback to estimation (GenAI SDK doesn't always provide a count)
                try:
                    enc = tiktoken.get_encoding("cl100k_base")
                    token_usage += sum(len(enc.encode(text)) for text in batch)
                except Exception:
                    # Rough estimation: 1 token ≈ 4 characters
                    token_usage += sum(len(text) // 4 for text in batch)

        return (embeddings, token_usage)

    def _calc_response_usage(self, model: str, credentials: dict, tokens: int) -> EmbeddingUsage:
        """
        Calculate response usage

        :param model: model name
        :param credentials: model credentials
        :param tokens: input tokens
        :return: usage
        """
        input_price_info = self.get_price(
            model=model, credentials=credentials, price_type=PriceType.INPUT, tokens=tokens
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

    def get_customizable_model_schema(self, model: str, credentials: dict) -> AIModelEntity:
        """
        generate custom model entities from credentials
        """
        entity = AIModelEntity(
            model=model,
            label=I18nObject(en_us=model),
            model_type=ModelType.TEXT_EMBEDDING,
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            model_properties={
                ModelPropertyKey.CONTEXT_SIZE: int(credentials.get("context_size", 512)),
                ModelPropertyKey.MAX_CHUNKS: 1,
            },
            parameter_rules=[],
            pricing=PriceConfig(
                input=Decimal(credentials.get("input_price", 0)),
                unit=Decimal(credentials.get("unit", 0)),
                currency=credentials.get("currency", "USD"),
            ),
        )
        return entity

    def _invoke_multimodal(
        self,
        model: str,
        credentials: dict,
        documents: list[MultiModalContent],
        user: str | None = None,
        input_type: EmbeddingInputType = EmbeddingInputType.DOCUMENT) -> MultiModalEmbeddingResult:
        """
        Invoke multimodal embedding model
        """
        service_account_info = decode_service_account_info(credentials)
        project_id = credentials["vertex_project_id"]
        location = credentials["vertex_location"]

        if service_account_info:
            SCOPES = [
                "https://www.googleapis.com/auth/cloud-platform",
                "https://www.googleapis.com/auth/generative-language"
            ]
            credential = service_account.Credentials.from_service_account_info(
                service_account_info,
                scopes=SCOPES
            )
            vertexai.init(
                project=project_id,
                location=location,
                credentials=credential
            )
        else:
            vertexai.init(project=project_id, location=location)
        
        multimodal_model = MultiModalEmbeddingModel.from_pretrained(model)

        (embeddings_batch, embedding_used_tokens) = self._multimodal_embedding_invoke(
            multimodal_model=multimodal_model,
            documents=documents,
            input_type=input_type
        )
        usage = self._calc_response_usage(model=model, credentials=credentials, tokens=embedding_used_tokens)
        result = MultiModalEmbeddingResult(
            model=model,
            embeddings=embeddings_batch,
            usage=usage,
        )
        return result

    def _multimodal_embedding_invoke(
        self,
        multimodal_model: MultiModalEmbeddingModel,
        documents: list[MultiModalContent],
        input_type: EmbeddingInputType = EmbeddingInputType.DOCUMENT
    ) -> tuple[list[list[float]], int]:
        """
        Invoke embedding model

        :param client: GenAI client
        :param model: model name
        :param texts: texts to embed
        :param input_type: input type
        :return: embeddings and used tokens
        """
        embeddings = []
        token_usage = 0

        # Process each text individually with GenAI SDK
        for document in documents:
            if document.content_type == MultiModalContentType.TEXT:
                response = multimodal_model.get_embeddings(contextual_text=document.content)
                embeddings.append(response.text_embedding)
                # Estimate token count for text (multimodalembedding API doesn't return token count)
                try:
                    enc = tiktoken.get_encoding("cl100k_base")
                    token_usage += len(enc.encode(document.content))
                except Exception:
                    # Rough estimation: 1 token ≈ 4 characters
                    token_usage += len(document.content) // 4
            elif document.content_type == MultiModalContentType.IMAGE:
                image = Image(image_bytes=base64.b64decode(document.content))
                response = multimodal_model.get_embeddings(image=image)
                embeddings.append(response.image_embedding)
                # For image embeddings, use standard estimation
                # Multimodal embedding models typically use ~85 tokens per image
                token_usage += 85
            else:
                raise ValueError(f"Unsupported content type: {document.content_type}")

        return (embeddings, token_usage)