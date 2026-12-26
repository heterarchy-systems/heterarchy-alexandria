"""Embedding provider composition helpers."""

from __future__ import annotations

from collections.abc import Callable

from app.memory.application.retrieval.embeddings.embedding_contract import (
    DEFAULT_EMBEDDING_DIMENSIONS,
    DEFAULT_EMBEDDING_MODEL,
    DEFAULT_EMBEDDING_THREADS,
    EmbeddingProvider,
    EmbeddingProviderName,
)
from app.memory.infrastructure.providers.native_fastembed_embedding_provider import (
    create_native_fastembed_embedding_provider,
)
from app.platform.config.memory_config import (
    EmbeddingModelArtifactConfig,
)


def create_embedding_provider(
    vector_enabled: bool,
    provider_name: EmbeddingProviderName,
    cache_dir: str | None,
    model_name: str = DEFAULT_EMBEDDING_MODEL,
    dimensions: int = DEFAULT_EMBEDDING_DIMENSIONS,
    threads: int = DEFAULT_EMBEDDING_THREADS,
    *,
    artifact_config_factory: Callable[[], EmbeddingModelArtifactConfig],
) -> EmbeddingProvider | None:
    """Create the configured local embedding provider.

    Args:
        threads: ONNX Runtime thread count for local E5 inference.
        artifact_config_factory: Required lazy settings owner for real model acquisition.

    Returns:
        EmbeddingProvider | None: Provider instance when vector recall can embed text.
    """
    if not vector_enabled or provider_name == "disabled":
        return None
    return create_native_fastembed_embedding_provider(
        model_name=model_name,
        dimensions=dimensions,
        cache_dir=cache_dir,
        threads=threads,
        artifact_config=artifact_config_factory(),
    )
