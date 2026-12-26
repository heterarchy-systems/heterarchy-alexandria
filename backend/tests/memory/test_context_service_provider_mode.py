"""Provider-mode regression contracts for Context retrieval construction."""

from __future__ import annotations

from dependency_injector import providers

from app.main import app


def test_embedding_provider_is_process_scoped_singleton() -> None:
    """The expensive local embedding model must be reused across Context services."""
    assert isinstance(
        app.state.container.memory.embedding_provider, providers.Singleton
    )
