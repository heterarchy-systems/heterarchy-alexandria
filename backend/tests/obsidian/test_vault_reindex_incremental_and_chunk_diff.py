"""Focused tests for incremental vault reindex, chunk diffing, and embedding updates."""

from __future__ import annotations

import os
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

import anyio
import pytest
from sqlalchemy import event, select, update

from app.memory.domain.contracts.context_contracts import ContextChunkEmbeddingUpdate
from app.memory.infrastructure.repositories.contexts.embeddings.obsidian_context_embedding_store import (
    ObsidianContextEmbeddingStore,
)
from app.obsidian.application.vault import vault_reindex
from app.obsidian.domain.contracts.obsidian_contracts import (
    ObsidianChunkIndex,
    ObsidianNoteIndex,
)
from app.obsidian.domain.event_enum.obsidian_enums import AlexandriaNoteType
from app.obsidian.infrastructure.models.obsidian_index_models import (
    ObsidianChunkORM,
    ObsidianFileORM,
)
from app.obsidian.infrastructure.repositories.obsidian_index_repository import (
    create_obsidian_index_repositories,
)
from app.platform.composition.obsidian import create_obsidian_runtime
from app.shared.exceptions.obsidian_exceptions import ObsidianNotFoundError
from app.shared.infrastructure.database import Database


def _database_url() -> str:
    return os.environ["DATABASE_URL"]


def _context_markdown(
    *,
    note_id: str,
    title: str,
    body: str,
    project: str = "perf-project",
) -> str:
    return (
        "---\n"
        "alexandria_type: context\n"
        f"id: {note_id}\n"
        f"title: {title}\n"
        "scope: PROJECT\n"
        f"project: {project}\n"
        "status: current\n"
        "---\n\n"
        f"# {title}\n\n{body}\n"
    )


def test_incremental_reindex_skips_unchanged_notes_off_event_loop(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Steady-state reindex skips unchanged files while preserving edges and manifest checks."""

    async def scenario() -> None:
        database = Database(database_url=_database_url(), create_schema=True)
        await database.initialize()
        session = database.session()
        try:
            repository = create_obsidian_index_repositories(session=session)
            service = create_obsidian_runtime(
                repository=repository,
                vault_path=str(tmp_path / "vault"),
                alexandria_root="Alexandria",
            )
            notes_dir = tmp_path / "vault" / "Alexandria" / "Contexts" / "Projects"
            notes_dir.mkdir(parents=True)
            note_a = notes_dir / "A Note.md"
            note_b = notes_dir / "B Note.md"
            note_a.write_text(
                _context_markdown(
                    note_id="ctx_inc_a",
                    title="A Note",
                    body="Initial body A.",
                ),
                encoding="utf-8",
            )
            note_b.write_text(
                _context_markdown(
                    note_id="ctx_inc_b",
                    title="B Note",
                    body="Shared body B.",
                ),
                encoding="utf-8",
            )
            first = await service.vault.reindex()
            assert first.files_seen == 2
            assert first.files_indexed == 2
            await session.execute(
                update(ObsidianFileORM).values(
                    indexed_at=datetime.now(UTC) + timedelta(seconds=10)
                )
            )
            await session.commit()

            loop_thread_id = threading.get_ident()
            original_indexer = vault_reindex.note_index_from_path
            parsed_calls: list[tuple[str, int]] = []

            def spy_indexer(
                path: Path, relative_path: str, alexandria_root: str
            ) -> ObsidianNoteIndex | None:
                parsed_calls.append((relative_path, threading.get_ident()))
                return original_indexer(path, relative_path, alexandria_root)

            monkeypatch.setattr(vault_reindex, "note_index_from_path", spy_indexer)

            noop = await service.vault.reindex()
            assert noop.files_seen == 2
            assert noop.files_indexed == 0
            assert noop.errors == ()
            assert noop.plan_fingerprint
            assert parsed_calls == []

            note_a.write_text(
                _context_markdown(
                    note_id="ctx_inc_a",
                    title="A Note",
                    body="Updated A linking [[Alexandria/Contexts/Projects/B Note.md]].",
                ),
                encoding="utf-8",
            )
            updated = await service.vault.reindex()
            assert updated.files_seen == 2
            assert updated.files_indexed == 1
            assert updated.edge_targets_resolved == 1
            assert updated.errors == ()
            assert len(parsed_calls) == 1
            assert parsed_calls[0][0] == "Alexandria/Contexts/Projects/A Note.md"
            assert parsed_calls[0][1] != loop_thread_id

            parsed_calls.clear()
            await session.execute(
                update(ObsidianFileORM).values(
                    indexed_at=datetime.now(UTC) + timedelta(seconds=10)
                )
            )
            await session.commit()
            duplicate_note = notes_dir / "C Duplicate.md"
            duplicate_note.write_text(
                _context_markdown(
                    note_id="ctx_inc_c_dup",
                    title="B Note",
                    body="Shared body B.",
                ),
                encoding="utf-8",
            )
            dup_result = await service.vault.reindex()
            assert dup_result.files_seen == 3
            assert dup_result.files_indexed == 0
            assert [d.error_code.value for d in dup_result.error_details] == [
                "DUPLICATE_CONTEXT_CONTENT"
            ]
            assert [path for path, _ in parsed_calls] == [
                "Alexandria/Contexts/Projects/C Duplicate.md"
            ]
        finally:
            await session.close()
            await database.shutdown()

    anyio.run(scenario)


def test_incremental_reindex_detects_same_size_same_mtime_rewrite_within_racy_window(
    tmp_path: Path,
) -> None:
    """Rewrites inside the racy-mtime window must be caught even with identical stat."""

    async def scenario() -> None:
        database = Database(database_url=_database_url(), create_schema=True)
        await database.initialize()
        session = database.session()
        try:
            repository = create_obsidian_index_repositories(session=session)
            service = create_obsidian_runtime(
                repository=repository,
                vault_path=str(tmp_path / "vault"),
                alexandria_root="Alexandria",
            )
            notes_dir = tmp_path / "vault" / "Alexandria" / "Contexts" / "Projects"
            notes_dir.mkdir(parents=True)
            note_path = notes_dir / "Racy.md"
            original_text = _context_markdown(
                note_id="ctx_racy_old",
                title="Racy Note",
                body="Exact length body.",
            )
            rewritten_text = _context_markdown(
                note_id="ctx_racy_new",
                title="Racy Note",
                body="Exact length body.",
            )
            assert len(original_text.encode("utf-8")) == len(
                rewritten_text.encode("utf-8")
            )
            note_path.write_text(original_text, encoding="utf-8")
            original_stat = note_path.stat()

            first = await service.vault.reindex()
            assert first.files_indexed == 1

            note_path.write_text(rewritten_text, encoding="utf-8")
            os.utime(
                note_path,
                ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns),
            )
            second = await service.vault.reindex()
            assert second.files_indexed == 1

            renamed = await service.notes.reader.read_note("ctx_racy_new")
            assert renamed.note_id == "ctx_racy_new"
            with pytest.raises(ObsidianNotFoundError):
                await service.notes.reader.read_note("ctx_racy_old")
        finally:
            await session.close()
            await database.shutdown()

    anyio.run(scenario)


def test_incremental_reindex_hash_verifies_touched_file_without_reparsing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Mtime-only touches should verify hash via Rust without full re-parsing."""

    async def scenario() -> None:
        database = Database(database_url=_database_url(), create_schema=True)
        await database.initialize()
        session = database.session()
        try:
            repository = create_obsidian_index_repositories(session=session)
            service = create_obsidian_runtime(
                repository=repository,
                vault_path=str(tmp_path / "vault"),
                alexandria_root="Alexandria",
            )
            notes_dir = tmp_path / "vault" / "Alexandria" / "Contexts" / "Projects"
            notes_dir.mkdir(parents=True)
            note_path = notes_dir / "Touched.md"
            note_path.write_text(
                _context_markdown(
                    note_id="ctx_touched",
                    title="Touched Note",
                    body="Unchanged bytes.",
                ),
                encoding="utf-8",
            )
            first = await service.vault.reindex()
            assert first.files_indexed == 1
            await session.execute(
                update(ObsidianFileORM).values(
                    indexed_at=datetime.now(UTC) + timedelta(seconds=10)
                )
            )
            await session.commit()

            stat = note_path.stat()
            os.utime(
                note_path,
                ns=(stat.st_atime_ns, stat.st_mtime_ns + 5_000_000_000),
            )
            parse_count = 0
            original_indexer = vault_reindex.note_index_from_path

            def spy_indexer(
                path: Path, relative_path: str, alexandria_root: str
            ) -> ObsidianNoteIndex | None:
                nonlocal parse_count
                parse_count += 1
                return original_indexer(path, relative_path, alexandria_root)

            monkeypatch.setattr(vault_reindex, "note_index_from_path", spy_indexer)
            touched = await service.vault.reindex()
            assert touched.files_seen == 1
            assert touched.files_indexed == 0
            assert touched.errors == ()
            assert parse_count == 0
        finally:
            await session.close()
            await database.shutdown()

    anyio.run(scenario)


def test_upsert_note_chunk_diff_preserves_unchanged_uuids_and_embeddings() -> None:
    """Upserts must preserve UUIDs/embeddings for unchanged chunks and avoid chunk writes on metadata-only edits."""

    def note_payload(
        *,
        title: str,
        chunks: tuple[ObsidianChunkIndex, ...],
    ) -> ObsidianNoteIndex:
        return ObsidianNoteIndex(
            note_id="chunk-diff-note",
            relative_path="Alexandria/Notes/ChunkDiff.md",
            alexandria_type=AlexandriaNoteType.CONTEXT,
            title=title,
            status="active",
            tags=("perf",),
            project="perf-project",
            source="test",
            content_hash=f"hash-{title}-{len(chunks)}",
            source_hash=f"src-{title}-{len(chunks)}",
            frontmatter={"id": "chunk-diff-note", "title": title, "scope": "PROJECT"},
            body=f"# {title}\n\nbody",
            size_bytes=120,
            modified_at=datetime.now(UTC),
            chunks=chunks,
        )

    async def scenario() -> None:
        database = Database(database_url=_database_url(), create_schema=True)
        await database.initialize()
        session = database.session()
        statements: list[str] = []

        def record_statement(
            _connection: object,
            _cursor: object,
            statement: str,
            _parameters: object,
            _context: object,
            _executemany: bool,
        ) -> None:
            statements.append(" ".join(statement.lower().split()))

        try:
            repository = create_obsidian_index_repositories(session=session)
            embedding_store = ObsidianContextEmbeddingStore(session=session)
            chunk_0 = ObsidianChunkIndex(
                chunk_index=0,
                heading_path="Intro",
                text="Stable chunk zero.",
                content_hash="hash-0",
                token_count=3,
            )
            chunk_1 = ObsidianChunkIndex(
                chunk_index=1,
                heading_path="Middle",
                text="Original chunk one.",
                content_hash="hash-1-old",
                token_count=3,
            )
            chunk_2 = ObsidianChunkIndex(
                chunk_index=2,
                heading_path="Tail",
                text="Trailing chunk two.",
                content_hash="hash-2",
                token_count=3,
            )
            await repository.writes.upsert_note(
                note_payload(title="v1", chunks=(chunk_0, chunk_1, chunk_2))
            )
            await session.commit()

            initial_rows = list(
                (
                    await session.scalars(
                        select(ObsidianChunkORM)
                        .where(ObsidianChunkORM.note_id == "chunk-diff-note")
                        .order_by(ObsidianChunkORM.chunk_index)
                    )
                ).all()
            )
            assert len(initial_rows) == 3
            id_by_index = {row.chunk_index: row.id for row in initial_rows}
            vector_0 = tuple(1.0 if i == 0 else 0.0 for i in range(384))
            vector_1 = tuple(1.0 if i == 1 else 0.0 for i in range(384))
            vector_2 = tuple(1.0 if i == 2 else 0.0 for i in range(384))
            indexed_at = datetime.now(UTC)
            updated_count = await embedding_store.update_chunk_embeddings(
                [
                    ContextChunkEmbeddingUpdate(
                        chunk_id=f"obsidian-chunk:{id_by_index[idx]}",
                        embedding=vec,
                        embedding_model="test-model",
                        embedding_dimensions=384,
                        embedding_provider="test-provider",
                        embedding_provider_version="v1",
                        embedding_pooling_mode="mean",
                        embedding_normalize=True,
                        embedding_fingerprint_key="fp-v1",
                        embedding_indexed_at=indexed_at,
                    )
                    for idx, vec in (
                        (0, vector_0),
                        (1, vector_1),
                        (2, vector_2),
                    )
                ]
            )
            assert updated_count == 3
            await session.commit()

            chunk_1_new = ObsidianChunkIndex(
                chunk_index=1,
                heading_path="Middle",
                text="Edited chunk one.",
                content_hash="hash-1-new",
                token_count=3,
            )
            chunk_3_new = ObsidianChunkIndex(
                chunk_index=3,
                heading_path="Appended",
                text="New chunk three.",
                content_hash="hash-3",
                token_count=3,
            )
            await repository.writes.upsert_note(
                note_payload(title="v2", chunks=(chunk_0, chunk_1_new, chunk_3_new))
            )
            await session.commit()

            diffed_rows = list(
                (
                    await session.scalars(
                        select(ObsidianChunkORM)
                        .where(ObsidianChunkORM.note_id == "chunk-diff-note")
                        .order_by(ObsidianChunkORM.chunk_index)
                    )
                ).all()
            )
            assert [row.chunk_index for row in diffed_rows] == [0, 1, 3]
            row_0, row_1, row_3 = diffed_rows
            assert row_0.id == id_by_index[0]
            assert row_0.embedding == vector_0
            assert row_0.embedding_fingerprint_key == "fp-v1"
            assert row_1.id != id_by_index[1]
            assert row_1.embedding is None
            assert row_1.text == "Edited chunk one."
            assert row_3.embedding is None
            assert row_3.text == "New chunk three."

            event.listen(
                database.engine.sync_engine,
                "before_cursor_execute",
                record_statement,
            )
            try:
                await repository.writes.upsert_note(
                    note_payload(
                        title="v2-meta-only",
                        chunks=(chunk_0, chunk_1_new, chunk_3_new),
                    )
                )
                await session.commit()
            finally:
                event.remove(
                    database.engine.sync_engine,
                    "before_cursor_execute",
                    record_statement,
                )

            chunk_writes = [
                stmt
                for stmt in statements
                if "obsidian_chunks" in stmt
                and stmt.startswith(("delete", "insert", "update"))
            ]
            assert chunk_writes == []
        finally:
            await session.close()
            await database.shutdown()

    anyio.run(scenario)


def test_update_chunk_embeddings_uses_batched_sql_without_selecting_chunks() -> None:
    """Embedding persistence must execute batched SQL UPDATEs without hydrating ORM chunks."""

    async def scenario() -> None:
        database = Database(database_url=_database_url(), create_schema=True)
        await database.initialize()
        session = database.session()
        statements: list[str] = []

        def record_statement(
            _connection: object,
            _cursor: object,
            statement: str,
            _parameters: object,
            _context: object,
            _executemany: bool,
        ) -> None:
            statements.append(" ".join(statement.lower().split()))

        try:
            repository = create_obsidian_index_repositories(session=session)
            await repository.writes.upsert_note(
                ObsidianNoteIndex(
                    note_id="batch-embed-note",
                    relative_path="Alexandria/Notes/BatchEmbed.md",
                    alexandria_type=AlexandriaNoteType.CONTEXT,
                    title="Batch Embed",
                    status="active",
                    tags=(),
                    project="perf-project",
                    source="test",
                    content_hash="batch-hash",
                    source_hash="batch-src-hash",
                    frontmatter={"id": "batch-embed-note", "scope": "PROJECT"},
                    body="# Batch Embed\n\nBody.",
                    size_bytes=50,
                    modified_at=datetime.now(UTC),
                    chunks=(
                        ObsidianChunkIndex(
                            chunk_index=0,
                            heading_path="A",
                            text="Chunk A",
                            content_hash="h-a",
                            token_count=2,
                        ),
                        ObsidianChunkIndex(
                            chunk_index=1,
                            heading_path="B",
                            text="Chunk B",
                            content_hash="h-b",
                            token_count=2,
                        ),
                    ),
                )
            )
            await session.commit()

            rows = list(
                (
                    await session.scalars(
                        select(ObsidianChunkORM)
                        .where(ObsidianChunkORM.note_id == "batch-embed-note")
                        .order_by(ObsidianChunkORM.chunk_index)
                    )
                ).all()
            )
            assert len(rows) == 2
            vec_first = tuple(1.0 if i == 5 else 0.0 for i in range(384))
            vec_second = tuple(1.0 if i == 6 else 0.0 for i in range(384))
            vec_override = tuple(1.0 if i == 7 else 0.0 for i in range(384))
            now = datetime.now(UTC)

            store = ObsidianContextEmbeddingStore(session=session)
            event.listen(
                database.engine.sync_engine,
                "before_cursor_execute",
                record_statement,
            )
            try:
                updated = await store.update_chunk_embeddings(
                    [
                        ContextChunkEmbeddingUpdate(
                            chunk_id=f"obsidian-chunk:{rows[0].id}",
                            embedding=vec_first,
                            embedding_model="model-a",
                            embedding_dimensions=384,
                            embedding_provider="prov-a",
                            embedding_provider_version="1.0",
                            embedding_pooling_mode="cls",
                            embedding_normalize=True,
                            embedding_fingerprint_key="fp-old",
                            embedding_indexed_at=now,
                        ),
                        ContextChunkEmbeddingUpdate(
                            chunk_id=f"obsidian-chunk:{rows[0].id}",
                            embedding=vec_override,
                            embedding_model="model-b",
                            embedding_dimensions=384,
                            embedding_provider="prov-b",
                            embedding_provider_version="2.0",
                            embedding_pooling_mode="mean",
                            embedding_normalize=False,
                            embedding_fingerprint_key="fp-new",
                            embedding_indexed_at=now,
                        ),
                        ContextChunkEmbeddingUpdate(
                            chunk_id=f"obsidian-chunk:{rows[1].id}",
                            embedding=vec_second,
                            embedding_model="model-b",
                            embedding_dimensions=384,
                            embedding_provider="prov-b",
                            embedding_provider_version="2.0",
                            embedding_pooling_mode="mean",
                            embedding_normalize=True,
                            embedding_fingerprint_key="fp-new",
                            embedding_indexed_at=now,
                        ),
                        ContextChunkEmbeddingUpdate(
                            chunk_id="obsidian-chunk:nonexistent-chunk-id",
                            embedding=vec_second,
                            embedding_model="model-b",
                            embedding_dimensions=384,
                            embedding_provider="prov-b",
                            embedding_provider_version="2.0",
                            embedding_pooling_mode="mean",
                            embedding_normalize=True,
                            embedding_fingerprint_key="fp-new",
                            embedding_indexed_at=now,
                        ),
                    ]
                )
            finally:
                event.remove(
                    database.engine.sync_engine,
                    "before_cursor_execute",
                    record_statement,
                )

            assert updated == 2
            chunk_selects = [
                stmt
                for stmt in statements
                if "obsidian_chunks" in stmt and stmt.startswith("select")
            ]
            chunk_updates = [
                stmt
                for stmt in statements
                if "obsidian_chunks" in stmt and stmt.startswith("update")
            ]
            assert chunk_selects == []
            assert len(chunk_updates) == 1

            refreshed = list(
                (
                    await session.scalars(
                        select(ObsidianChunkORM)
                        .where(ObsidianChunkORM.note_id == "batch-embed-note")
                        .order_by(ObsidianChunkORM.chunk_index)
                    )
                ).all()
            )
            assert refreshed[0].embedding == vec_override
            assert refreshed[0].embedding_model == "model-b"
            assert refreshed[0].embedding_normalize is False
            assert refreshed[0].embedding_fingerprint_key == "fp-new"
            assert refreshed[1].embedding == vec_second
            assert refreshed[1].embedding_normalize is True
        finally:
            await session.close()
            await database.shutdown()

    anyio.run(scenario)
