"""PostgreSQL transaction boundaries for embedding backfill and forced reindex."""

from collections.abc import Sequence
from pathlib import Path

import anyio
from sqlalchemy import event, select
from tests.memory.context_embedding_test_providers import FakeEmbeddingProvider
from tests.memory.context_services import create_context_services, temporary_database
from tests.memory.obsidian_context_seed import seed_obsidian_context

from app.memory.application.retrieval.embeddings.embedding_contract import (
    EmbeddingDocument,
)
from app.memory.infrastructure.context_embedding_batch_transaction import (
    SqlAlchemyContextEmbeddingBatchTransaction,
)
from app.memory.infrastructure.providers.native_extension_loader import (
    create_native_context_retrieval_kernel_provider,
)
from app.obsidian.infrastructure.models.obsidian_index_models import ObsidianChunkORM


def test_reindex_releases_reads_and_commits_pending_before_forced_inference(
    tmp_path: Path,
) -> None:
    events: list[str] = []

    class Provider(FakeEmbeddingProvider):
        def embed_documents(
            self, documents: Sequence[EmbeddingDocument]
        ) -> list[list[float]]:
            (document,) = documents
            events.append(document.title)
            return super().embed_documents(documents)

    async def scenario() -> None:
        async with temporary_database() as database, database.session() as session:
            embedding = create_context_services(
                session,
                create_native_context_retrieval_kernel_provider(),
                embedding_provider=Provider(dimensions=384),
                vector_retrieval_enabled=True,
                embedding_batch_transaction=SqlAlchemyContextEmbeddingBatchTransaction(
                    session
                ),
            ).embedding
            for title in ("existing", "pending"):
                await seed_obsidian_context(
                    session, tmp_path, note_id=title, title=title, body=f"{title} body"
                )
                if title == "existing":
                    assert (await embedding.reindex(limit=1)).updated == 1

            events.clear()
            event.listen(
                session.sync_session,
                "after_rollback",
                lambda _: events.append("release"),
            )
            event.listen(
                session.sync_session, "after_commit", lambda _: events.append("commit")
            )
            result = await embedding.reindex(limit=2, force=True)

            assert events == [
                "release",
                "pending",
                "commit",
                "existing",
                "commit",
            ]
            assert result.scanned == result.updated == 2
            async with database.session() as observer:
                stored = await observer.scalars(
                    select(ObsidianChunkORM.note_id).where(
                        ObsidianChunkORM.embedding.is_not(None)
                    )
                )
                assert set(stored) == {"pending", "existing"}

    anyio.run(scenario)
