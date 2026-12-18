"""Offline and Azure embedding providers for the 384-dimensional contract index."""

import hashlib
import math
import re
from functools import lru_cache
from typing import Any, Protocol

from app.config import Settings, get_settings

EMBEDDING_DIM = 384


class EmbeddingProvider(Protocol):
    async def embed_texts(self, texts: list[str]) -> list[list[float]]: ...


class MockEmbeddingProvider:
    async def embed_texts(self, texts: list[str]) -> list[list[float]]:
        result = []
        for value in texts:
            vector = [0.0] * EMBEDDING_DIM
            tokens = re.findall(r"\w+", value.casefold())
            features = ["t:" + token for token in tokens]
            for token in tokens:
                padded = "  " + token + "  "
                features.extend(
                    "g:" + padded[i : i + 3] for i in range(len(padded) - 2)
                )
            for feature in features:
                digest = hashlib.sha256(feature.encode("utf-8")).digest()
                index = int.from_bytes(digest[:4], "big") % EMBEDDING_DIM
                vector[index] += 1.0 if digest[4] & 1 else -1.0
            norm = math.sqrt(sum(item * item for item in vector))
            if norm == 0:
                vector[0], norm = 1.0, 1.0
            result.append([item / norm for item in vector])
        return result


def _azure_token_provider(credential: Any = None) -> Any:
    from azure.identity.aio import DefaultAzureCredential, get_bearer_token_provider

    return get_bearer_token_provider(
        credential or DefaultAzureCredential(),
        "https://cognitiveservices.azure.com/.default",
    )


def _foundry_url(endpoint: str) -> str:
    base = endpoint.rstrip("/")
    return base + "/" if base.endswith("/openai/v1") else base + "/openai/v1/"


class AzureEmbeddingProvider:
    def __init__(self, settings: Settings, *, client: Any = None) -> None:
        self.settings = settings
        self.credential: Any = None
        if client is None:
            from openai import AsyncAzureOpenAI, AsyncOpenAI

            if settings.azure_use_workload_identity:
                from azure.identity.aio import DefaultAzureCredential

                self.credential = DefaultAzureCredential()
            credential = (
                _azure_token_provider(self.credential)
                if settings.azure_use_workload_identity
                else None
            )
            if settings.azure_openai_mode == "classic":
                kwargs: dict[str, Any] = {
                    "azure_endpoint": settings.azure_openai_endpoint,
                    "api_version": settings.azure_openai_api_version,
                }
                if credential:
                    kwargs["azure_ad_token_provider"] = credential
                else:
                    kwargs["api_key"] = settings.azure_openai_api_key
                client = AsyncAzureOpenAI(**kwargs)
            else:
                client = AsyncOpenAI(
                    base_url=_foundry_url(settings.azure_openai_endpoint),
                    api_key=credential or settings.azure_openai_api_key,
                )
        self.client = client

    async def aclose(self) -> None:
        try:
            await self.client.close()
        finally:
            if self.credential is not None:
                await self.credential.close()

    async def embed_texts(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        response = await self.client.embeddings.create(
            model=self.settings.azure_openai_embedding_deployment,
            input=texts,
            dimensions=EMBEDDING_DIM,
        )
        rows = sorted(response.data, key=lambda item: item.index)
        vectors = [list(item.embedding) for item in rows]
        if len(vectors) != len(texts) or any(
            len(vec) != EMBEDDING_DIM
            or not all(math.isfinite(x) for x in vec)
            or not any(vec)
            for vec in vectors
        ):
            raise ValueError("Embedding response has invalid dimensions or values")
        return vectors


def get_embedding_provider(settings: Settings | None = None) -> EmbeddingProvider:
    if settings is None:
        return _shared_embedding_provider()
    return (
        AzureEmbeddingProvider(settings)
        if settings.llm_provider == "azure"
        else MockEmbeddingProvider()
    )


@lru_cache(maxsize=1)
def _shared_embedding_provider() -> EmbeddingProvider:
    return get_embedding_provider(get_settings())


async def close_shared_embedding_provider() -> None:
    if _shared_embedding_provider.cache_info().currsize:
        provider = _shared_embedding_provider()
        try:
            if isinstance(provider, AzureEmbeddingProvider):
                await provider.aclose()
        finally:
            _shared_embedding_provider.cache_clear()
