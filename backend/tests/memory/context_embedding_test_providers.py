"""Deterministic embedding providers shared by Context retrieval tests."""

from __future__ import annotations

from collections.abc import Sequence

from app.memory.application.retrieval.embeddings.embedding_contract import (
    EmbeddingDocument,
    EmbeddingProvider,
)

TEST_EMBEDDING_DIMENSIONS = 384


def unit_vector(index: int) -> list[float]:
    vector = [0.0] * TEST_EMBEDDING_DIMENSIONS
    vector[index] = 1.0
    return vector


class FakeEmbeddingProvider(EmbeddingProvider):
    """Deterministic local byte-bucket embedding provider for tests."""

    def __init__(
        self,
        model_name: str = "fake-local-embedding",
        dimensions: int = 8,
        provider_name: str = "FAKE_LOCAL",
    ) -> None:
        self._model_name = model_name
        self._dimensions = dimensions
        self._provider_name = provider_name

    @property
    def provider_name(self) -> str:
        return self._provider_name

    @property
    def model_name(self) -> str:
        return self._model_name

    @property
    def dimensions(self) -> int:
        return self._dimensions

    def embed_documents(
        self, documents: Sequence[EmbeddingDocument]
    ) -> list[list[float]]:
        return [self._embed(doc.content) for doc in documents]

    def embed_query(self, text: str) -> list[float]:
        return self._embed(text)

    def _embed(self, text: str) -> list[float]:
        buckets = [0.0 for _ in range(self.dimensions)]
        for index, byte in enumerate(text.encode("utf-8")):
            buckets[index % self.dimensions] += float(byte) / 255.0
        magnitude = sum(value * value for value in buckets) ** 0.5 or 1.0
        return [value / magnitude for value in buckets]


class KeywordEmbeddingProvider(EmbeddingProvider):
    """Deterministic provider that maps test keywords to stable vectors."""

    @property
    def provider_name(self) -> str:
        return "KEYWORD_TEST"

    @property
    def model_name(self) -> str:
        return "keyword-test-model"

    @property
    def dimensions(self) -> int:
        return TEST_EMBEDDING_DIMENSIONS

    def embed_documents(
        self, documents: Sequence[EmbeddingDocument]
    ) -> list[list[float]]:
        return [self._embed(doc.content) for doc in documents]

    def embed_query(self, text: str) -> list[float]:
        return self._embed(text)

    def _embed(self, text: str) -> list[float]:
        if "semantic-target" in text or "query-alias" in text:
            return unit_vector(0)
        if "distractor" in text:
            return unit_vector(1)
        return unit_vector(2)


class MeanPoolingUpgradeEmbeddingProvider(KeywordEmbeddingProvider):
    """Provider stand-in for same model/dimensions after a pooling upgrade."""

    @property
    def provider_version(self) -> str:
        return "pooling-upgrade-v2"

    @property
    def pooling_mode(self) -> str:
        return "mean-v2"
