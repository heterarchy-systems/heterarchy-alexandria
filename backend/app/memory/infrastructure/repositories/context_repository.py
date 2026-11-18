"""Stable SQLAlchemy repository facade for Context storage and retrieval."""

from __future__ import annotations

from app.memory.domain.repositories.contexts.context_repository import (
    IContextRepository,
)
from app.memory.infrastructure.repositories.contexts.embeddings.context_embedding_store import (
    ContextEmbeddingStore,
)
from app.memory.infrastructure.repositories.contexts.records.context_record_mutation_store import (
    ContextRecordMutationStore,
)
from app.memory.infrastructure.repositories.contexts.records.context_record_query_store import (
    ContextRecordQueryStore,
)
from app.memory.infrastructure.repositories.contexts.search.context_search_store import (
    ContextSearchStore,
)


class SqlAlchemyContextRepository(
    ContextRecordQueryStore,
    ContextRecordMutationStore,
    ContextSearchStore,
    ContextEmbeddingStore,
    IContextRepository,
):
    """Run Context queries, mutations, search, and embedding work on one session."""
