"""Context Vault persistence command contracts."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from app.shared.types.embedding_types import EmbeddingVector


@dataclass(frozen=True, slots=True, kw_only=True)
class ContextChunkEmbeddingUpdate:
    """Fields required to update one context chunk embedding."""

    chunk_id: str
    embedding: EmbeddingVector
    embedding_model: str
    embedding_dimensions: int
    embedding_provider: str
    embedding_provider_version: str
    embedding_pooling_mode: str
    embedding_normalize: bool
    embedding_fingerprint_key: str
    embedding_indexed_at: datetime
