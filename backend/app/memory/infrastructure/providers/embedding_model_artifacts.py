"""Stream the fixed multilingual-E5 snapshot through Python-owned IO."""

from __future__ import annotations

from pathlib import Path

from app.memory.infrastructure.providers.artifact_cache.artifact_contracts import (
    SinkProtocol as EmbeddingModelArtifactSink,
    cache_error,
)
from app.memory.infrastructure.providers.artifact_cache.artifact_session import (
    ArtifactCache,
)
from app.platform.config.memory_config import (
    EmbeddingModelArtifactConfig,
)


def stream_embedding_model_artifacts(
    cache_dir: str | None,
    config: EmbeddingModelArtifactConfig,
    sink: EmbeddingModelArtifactSink,
) -> str:
    """Stream a pinned snapshot, importing HTTP acquisition only after a cache miss.

    Args:
        sink: Caller-owned builder that receives named assets and bounded chunks.
    """
    try:
        cache_root = _resolve_cache_root(cache_dir, config)
        with ArtifactCache(cache_root) as cache:
            revision = cache.reader.stream_complete_snapshot(
                sink, expected_revision=None
            )
            if revision is not None:
                return revision
            from app.memory.infrastructure.providers.embedding_model_artifact_acquisition import (
                acquire_and_stream,
            )

            return acquire_and_stream(cache, config, sink)
    except OSError, UnicodeError:
        cache_error("cache or remote operation failed")


def _resolve_cache_root(
    cache_dir: str | None,
    config: EmbeddingModelArtifactConfig,
) -> Path:
    """Resolve the cache root: HF_HOME, then explicit cache directory, then FastEmbed default."""
    if config.hf_home is not None:
        selected = config.hf_home
    elif cache_dir is not None:
        if not cache_dir.strip():
            cache_error("cache path is invalid")
        selected = Path(cache_dir)
    else:
        selected = config.fallback_cache_dir
    try:
        return selected.resolve(strict=False)
    except OSError, RuntimeError, ValueError:
        cache_error("cache path is invalid")
