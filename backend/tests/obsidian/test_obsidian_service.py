"""Obsidian vault service behavior tests."""

from __future__ import annotations

import asyncio
import os
import threading
from datetime import UTC, datetime
from pathlib import Path

import anyio
import pytest
from fastapi.testclient import TestClient
from pytest import MonkeyPatch
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import AsyncSession
from tests.contract_builder import build
from tests.in_process_index_lock import create_test_index_maintenance_coordinator
from tests.memory.compact_source_fixture import DeterministicCompactSourceReader
from tests.obsidian.note_seed import save_note
from tests.obsidian.runtime_fixture import create_test_obsidian_runtime

from app.main import app
from app.memory.application.memory_compacts.lifecycle.memory_compact_service import (
    MemoryCompactService,
)
from app.memory.application.memory_compacts.lifecycle.memory_compact_signature import (
    compact_state_hash,
)
from app.memory.domain.event_enum.memory_compact_enums import MemoryCompactStatus
from app.memory.domain.repositories.memory_compacts.memory_compact_repository_contracts import (
    MemoryCompactCreate,
    MemoryCompactSourceRefCreate,
)
from app.memory.infrastructure.repositories.memory_compact_repository import (
    ObsidianMemoryCompactRepository,
)
from app.obsidian.application.vault import vault_reindex
from app.obsidian.application.service.vault import obsidian_vault_move_service
from app.obsidian.domain.contracts.obsidian_contracts import (
    ObsidianChunkIndex,
    ObsidianNoteIndex,
    ObsidianSaveNote,
    ObsidianSearchQuery,
    ObsidianVaultMoveApplyRequest,
    ObsidianVaultMovePlanRequest,
    ObsidianVaultMoveRequest,
    ObsidianWriteNote,
)
from app.obsidian.domain.entities.obsidian_note import ObsidianNote
from app.obsidian.domain.event_enum.obsidian_enums import (
    AlexandriaNoteType,
    ObsidianFrontmatterMode,
    ObsidianIndexStatus,
    ObsidianWriteMatchBy,
    ObsidianWriteMode,
    ObsidianWriteOperation,
)
from app.obsidian.infrastructure.models import (
    obsidian_index_models as _obsidian_index_models,
)
from app.obsidian.infrastructure.models.obsidian_index_models import (
    ObsidianChunkORM,
    ObsidianFileORM,
)
from app.obsidian.infrastructure.repositories.obsidian_index_repository import (
    create_obsidian_index_repositories,
)
from app.obsidian.interface.schemas.obsidian.notes.obsidian_note_schema import (
    ObsidianWriteNoteRequest,
)
from app.platform.composition.obsidian import ObsidianRuntime
from app.shared.application.index_maintenance_coordinator import (
    IndexMaintenanceCoordinator,
)
from app.shared.exceptions.obsidian_exceptions import (
    ObsidianIdentityConflictError,
    ObsidianIndexWriteError,
    ObsidianNotFoundError,
    ObsidianValidationError,
    ObsidianWriteConflictError,
    ObsidianWriteTargetNotFoundError,
)
from app.shared.infrastructure.database import Database
from app.shared.serialization.orjson_codec import loads_json

_OBSIDIAN_MODELS_LOADED = _obsidian_index_models


def _database_url() -> str:
    return os.environ["DATABASE_URL"]


async def _service(
    tmp_path: Path,
    *,
    coordinator: IndexMaintenanceCoordinator | None = None,
    alexandria_root: str = "Alexandria",
) -> tuple[Database, AsyncSession, ObsidianRuntime]:
    database = Database(database_url=_database_url())
    session = database.session()
    service = create_test_obsidian_runtime(
        repository=create_obsidian_index_repositories(session=session),
        vault_path=tmp_path / "vault",
        alexandria_root=alexandria_root,
        index_maintenance_coordinator=coordinator,
    )
    return database, session, service


def test_note_write_waits_for_active_vault_reindex_lane(tmp_path: Path) -> None:
    """Note persistence must not overlap an active vault index writer."""

    async def scenario() -> tuple[bool, str]:
        coordinator = create_test_index_maintenance_coordinator()
        database, session, service = await _service(
            tmp_path,
            coordinator=coordinator,
        )
        maintenance_entered = anyio.Event()
        release_maintenance = anyio.Event()
        write_finished = anyio.Event()
        note_path = "Alexandria/Concurrency/Queued Note.md"
        absolute_path = tmp_path / "vault" / note_path

        async def maintenance() -> None:
            async with coordinator.operation("vault_reindex"):
                maintenance_entered.set()
                await release_maintenance.wait()

        async def writer() -> None:
            await maintenance_entered.wait()
            await save_note(
                service.notes,
                build(
                    ObsidianSaveNote,
                    title="Queued Note",
                    body="# Queued Note\n",
                    alexandria_type=AlexandriaNoteType.CONTEXT,
                    note_id="queued-note",
                    relative_path=note_path,
                    project="heterarchy-alexandria",
                    frontmatter={"scope": "PROJECT"},
                ),
            )
            write_finished.set()

        try:
            async with anyio.create_task_group() as group:
                group.start_soon(maintenance)
                group.start_soon(writer)
                await maintenance_entered.wait()
                with anyio.move_on_after(0.05):
                    await write_finished.wait()
                assert not write_finished.is_set()
                assert not absolute_path.exists()
                release_maintenance.set()

            note = await service.notes.reader.read_note("queued-note")
            return absolute_path.exists(), note.index_status.value
        finally:
            await session.close()
            await database.shutdown()

    exists, index_status = anyio.run(scenario)

    assert exists is True
    assert index_status == ObsidianIndexStatus.INDEXED.value


def test_obsidian_index_bounds_and_overlaps_large_canonical_note_chunks(
    tmp_path: Path,
) -> None:
    """Canonical Obsidian indexing should use bounded overlapping search chunks."""

    async def scenario() -> list[str]:
        database, session, service = await _service(tmp_path)
        try:
            note_id = "context_large_search_chunk"
            await save_note(
                service.notes,
                build(
                    ObsidianSaveNote,
                    title="Large Search Chunk",
                    body="# Large Search Chunk\n\n"
                    + " ".join(f"검색토큰-{index}" for index in range(600)),
                    alexandria_type=AlexandriaNoteType.CONTEXT,
                    note_id=note_id,
                    project="heterarchy-alexandria",
                    frontmatter={"scope": "PROJECT"},
                ),
            )
            rows = await session.scalars(
                select(ObsidianChunkORM)
                .where(ObsidianChunkORM.note_id == note_id)
                .order_by(ObsidianChunkORM.chunk_index)
            )
            return [chunk.text for chunk in rows.all()]
        finally:
            await session.close()
            await database.shutdown()

    chunk_texts = anyio.run(scenario)

    assert len(chunk_texts) > 2
    assert all(len(chunk_text) <= 1400 for chunk_text in chunk_texts)
    first_tail = set(chunk_texts[0].split()[-15:])
    second_head = set(chunk_texts[1].split()[:30])
    assert len(first_tail & second_head) >= 5


def test_obsidian_reindex_searches_frontmatter_notes(tmp_path: Path) -> None:
    """Reindex should classify official notes and search them through PostgreSQL FTS."""

    async def scenario() -> None:
        database, session, service = await _service(tmp_path)
        try:
            notes_dir = tmp_path / "vault" / "Alexandria" / "Contexts" / "Decisions"
            notes_dir.mkdir(parents=True)
            (notes_dir / "Storage.md").write_text(
                "---\n"
                "alexandria_type: context\n"
                "id: ctx_storage\n"
                "title: Obsidian Storage\n"
                "tags:\n"
                "  - obsidian\n"
                "status: active\n"
                "created_at: '2026-05-25T00:00:00Z'\n"
                "source: human\n"
                "project: heterarchy-alexandria\n"
                "---\n\n"
                "# Obsidian Storage\n\nPostgreSQL is a rebuildable search cache.\n",
                encoding="utf-8",
            )
            result = await service.vault.reindex()
            hits = await service.notes.search(
                ObsidianSearchQuery(
                    query="rebuildable search cache",
                    limit=3,
                    alexandria_type=None,
                    project=None,
                ),
                refresh=False,
            )
        finally:
            await session.close()
            await database.shutdown()

        assert result.files_seen == 1
        assert result.files_indexed == 1
        assert [(hit.note.note_id, hit.note.relative_path) for hit in hits] == [
            ("ctx_storage", "Alexandria/Contexts/Decisions/Storage.md")
        ]

    anyio.run(scenario)


def test_obsidian_reindex_excludes_hidden_internal_vault_directories(
    tmp_path: Path,
) -> None:
    """Vault-root scans must not treat Obsidian trash or metadata as managed notes."""

    async def scenario() -> tuple[int, int, tuple[str, ...], list[str]]:
        database, session, service = await _service(tmp_path, alexandria_root=".")
        vault = tmp_path / "vault"
        canonical_dir = vault / "Contexts" / "Projects"
        canonical_dir.mkdir(parents=True)
        canonical_body = (
            "---\nalexandria_type: context\nid: ctx_identity_winner\n"
            "title: Canonical Winner\nstatus: active\n---\n\n# Canonical Winner\n"
        )
        (canonical_dir / "Canonical Winner.md").write_text(
            canonical_body,
            encoding="utf-8",
        )
        trash_dir = vault / ".trash" / "Alexandria" / "Identity Quarantine"
        trash_dir.mkdir(parents=True)
        (trash_dir / "Historical Copy.md").write_text(
            canonical_body.replace("Canonical Winner", "Historical Copy"),
            encoding="utf-8",
        )
        obsidian_dir = vault / ".obsidian" / "plugins" / "example"
        obsidian_dir.mkdir(parents=True)
        (obsidian_dir / "README.md").write_text("# Plugin Metadata\n", encoding="utf-8")
        try:
            result = await service.vault.reindex()
            source_snapshot = await service.inventory.source_snapshot(max_notes=16)
            assert source_snapshot.complete is True
            paths = [note.relative_path for note in source_snapshot.notes]
        finally:
            await session.close()
            await database.shutdown()
        return result.files_seen, result.files_indexed, result.errors, paths

    files_seen, files_indexed, errors, paths = anyio.run(scenario)

    assert files_seen == 1
    assert files_indexed == 1
    assert errors == ()
    assert paths == ["Contexts/Projects/Canonical Winner.md"]


def test_obsidian_reindex_reports_skip_reasons_and_late_edge_resolution(
    tmp_path: Path,
) -> None:
    """Reindex counts should explain skips and late graph target repairs."""

    async def scenario() -> None:
        database, session, service = await _service(tmp_path)
        try:
            root = tmp_path / "vault" / "Alexandria" / "Indexes"
            root.mkdir(parents=True)
            (root / "A Owner.md").write_text(
                "---\n"
                "alexandria_type: job_plan\n"
                "id: owner-late-edge\n"
                "title: A Owner\n"
                "status: active\n"
                "---\n\n"
                "# A Owner\n\n[[Alexandria/Indexes/Z Target.md]]\n",
                encoding="utf-8",
            )
            (root / "Z Target.md").write_text(
                "---\n"
                "alexandria_type: job_plan\n"
                "id: target-late-edge\n"
                "title: Z Target\n"
                "status: active\n"
                "---\n\n# Z Target\n",
                encoding="utf-8",
            )
            (root / "Unmanaged.md").write_text(
                "# Unmanaged\n\nNo Alexandria frontmatter.\n",
                encoding="utf-8",
            )

            result = await service.vault.reindex()
        finally:
            await session.close()
            await database.shutdown()

        assert result.files_seen == 3
        assert result.files_indexed == 2
        assert result.files_skipped == 1
        assert result.skip_reasons == {"missing_alexandria_frontmatter": 1}
        assert result.edge_targets_resolved == 1

    anyio.run(scenario)


def test_obsidian_reindex_discards_missing_note_indexes(tmp_path: Path) -> None:
    """Missing Markdown should leave no searchable or stale derived rows."""

    async def scenario() -> tuple[list[str], int, int]:
        database, session, service = await _service(tmp_path)
        try:
            note = await save_note(
                service.notes,
                build(
                    ObsidianSaveNote,
                    title="Temporary stale context",
                    body="# Temporary stale context\n\nstale search marker",
                    alexandria_type=AlexandriaNoteType.CONTEXT,
                    note_id="ctx_temporary_stale",
                    frontmatter={"scope": "GLOBAL"},
                ),
            )
            (tmp_path / "vault" / note.relative_path).unlink()
            reindex = await service.vault.reindex()
            hits = await service.notes.search(
                ObsidianSearchQuery(
                    query="stale search marker",
                    alexandria_type=AlexandriaNoteType.CONTEXT,
                    project=None,
                ),
                refresh=False,
            )
            status = await service.vault.status()
        finally:
            await session.close()
            await database.shutdown()

        return (
            [hit.note.relative_path for hit in hits],
            reindex.stale_marked,
            status.stale_notes,
        )

    assert anyio.run(scenario) == ([], 1, 0)


def test_obsidian_search_filters_stale_notes_before_fts_limit(
    tmp_path: Path,
) -> None:
    """Stale FTS rows should not crowd indexed notes out of limited searches."""

    async def scenario() -> list[str]:
        database, session, service = await _service(tmp_path)
        try:
            stale_paths: list[str] = []
            for index in range(3):
                note = await save_note(
                    service.notes,
                    build(
                        ObsidianSaveNote,
                        title=f"Temporary stale context {index}",
                        body=(
                            f"# Temporary stale context {index}\n\n"
                            "crowdouttoken crowdouttoken crowdouttoken"
                        ),
                        alexandria_type=AlexandriaNoteType.CONTEXT,
                        note_id=f"ctx_stale_crowdout_{index}",
                        frontmatter={"scope": "GLOBAL"},
                    ),
                )
                stale_paths.append(note.relative_path)
            await save_note(
                service.notes,
                build(
                    ObsidianSaveNote,
                    title="Durable context kept",
                    body="# Durable context kept\n\ncrowdouttoken",
                    alexandria_type=AlexandriaNoteType.CONTEXT,
                    note_id="ctx_durable_crowdout",
                    frontmatter={"scope": "GLOBAL"},
                ),
            )
            for relative_path in stale_paths:
                (tmp_path / "vault" / relative_path).unlink()
            await service.vault.reindex()
            hits = await service.notes.search(
                ObsidianSearchQuery(
                    query="crowdouttoken", limit=1, alexandria_type=None, project=None
                ),
                refresh=False,
            )
        finally:
            await session.close()
            await database.shutdown()

        return [hit.note.note_id for hit in hits]

    assert anyio.run(scenario) == ["ctx_durable_crowdout"]


def test_obsidian_fts_search_does_not_select_embedding_column(
    tmp_path: Path,
) -> None:
    """FTS search should hydrate only chunk fields required for its response."""

    async def scenario() -> tuple[list[str], list[str], tuple[str, ...]]:
        database, session, service = await _service(tmp_path)
        statements: list[str] = []

        def capture_statement(
            _connection: object,
            _cursor: object,
            statement: str,
            _parameters: object,
            _context: object,
            _executemany: bool,
        ) -> None:
            statements.append(statement)

        try:
            note_id = "ctx_fts_projection"
            await save_note(
                service.notes,
                build(
                    ObsidianSaveNote,
                    title="FTS projection",
                    body="# FTS projection\n\nprojectionguardtoken",
                    alexandria_type=AlexandriaNoteType.CONTEXT,
                    note_id=note_id,
                    frontmatter={"scope": "GLOBAL"},
                ),
            )
            event.listen(
                database.engine.sync_engine,
                "before_cursor_execute",
                capture_statement,
            )
            hits = await service.notes.search(
                ObsidianSearchQuery(
                    query="projectionguardtoken",
                    limit=1,
                    alexandria_type=None,
                    project=None,
                ),
                refresh=False,
            )
        finally:
            event.remove(
                database.engine.sync_engine,
                "before_cursor_execute",
                capture_statement,
            )
            await session.close()
            await database.shutdown()

        return (
            [hit.note.note_id for hit in hits],
            [hit.excerpt for hit in hits],
            tuple(statements),
        )

    note_ids, excerpts, statements = anyio.run(scenario)

    assert note_ids == ["ctx_fts_projection"]
    assert excerpts == ["# FTS projection projectionguardtoken"]
    chunk_selects = tuple(
        statement
        for statement in statements
        if "FROM obsidian_chunks" in statement
        and statement.lstrip().startswith("SELECT")
    )
    assert chunk_selects
    assert all(
        "obsidian_chunks.embedding" not in statement for statement in chunk_selects
    )


def test_obsidian_reindex_triggers_embedding_reindex_when_hook_is_configured(
    tmp_path: Path,
) -> None:
    """Reindex should trigger embedding backfill after vault index rebuild."""

    async def scenario() -> tuple[bool, int]:
        database = Database(database_url=_database_url())
        session = database.session()
        try:
            repository = create_obsidian_index_repositories(session=session)
            note_path = tmp_path / "vault" / "Alexandria" / "Contexts" / "Decisions"
            note_path.mkdir(parents=True, exist_ok=True)
            (note_path / "Reindex.md").write_text(
                "---\n"
                "alexandria_type: context\n"
                "id: ctx_reindex\n"
                "title: Reindex Hook\n"
                "tags:\n"
                "  - obsidian\n"
                "status: active\n"
                "source: human\n"
                "project: heterarchy-alexandria\n"
                "---\n\n"
                "# Reindex Hook\n\nTrigger embedding reindex.\n",
                encoding="utf-8",
            )

            called = False

            async def hook() -> None:
                nonlocal called
                called = True

            service = create_test_obsidian_runtime(
                repository=repository,
                vault_path=tmp_path / "vault",
                context_reindex_hook=hook,
            )
            result = await service.vault.reindex()
        finally:
            await session.close()
            await database.shutdown()

        return called, result.files_indexed

    called, files_indexed = anyio.run(scenario)

    assert called is True
    assert files_indexed == 1


def test_obsidian_reindex_handles_note_id_change_for_same_path(
    tmp_path: Path,
) -> None:
    """Reindex should replace stale path rows when frontmatter id changes."""

    async def scenario() -> tuple[int, int, str, bool]:
        database, session, service = await _service(tmp_path)
        try:
            notes_dir = tmp_path / "vault" / "Alexandria" / "Contexts" / "Decisions"
            notes_dir.mkdir(parents=True)
            note_path = notes_dir / "Storage.md"
            note_path.write_text(
                "---\n"
                "alexandria_type: context\n"
                "id: ctx_storage_old\n"
                "title: Obsidian Storage\n"
                "tags:\n"
                "  - obsidian\n"
                "status: active\n"
                "source: human\n"
                "project: heterarchy-alexandria\n"
                "---\n\n"
                "# Obsidian Storage\n\nOriginal id.\n",
                encoding="utf-8",
            )
            first = await service.vault.reindex()
            note_path.write_text(
                "---\n"
                "alexandria_type: context\n"
                "id: ctx_storage_new\n"
                "title: Obsidian Storage\n"
                "tags:\n"
                "  - obsidian\n"
                "status: active\n"
                "source: human\n"
                "project: heterarchy-alexandria\n"
                "---\n\n"
                "# Obsidian Storage\n\nRenamed id.\n",
                encoding="utf-8",
            )
            second = await service.vault.reindex()
            renamed = await service.notes.reader.read_note("ctx_storage_new")
            try:
                await service.notes.reader.read_note("ctx_storage_old")
            except ObsidianNotFoundError:
                old_id_missing = True
            else:
                old_id_missing = False
        finally:
            await session.close()
            await database.shutdown()
        return first.files_indexed, second.files_indexed, renamed.body, old_id_missing

    first_indexed, second_indexed, body, old_id_missing = anyio.run(scenario)

    assert first_indexed == 1
    assert second_indexed == 1
    assert "Renamed id." in body
    assert old_id_missing is True


def test_obsidian_reindex_reads_existing_embeddings_before_file_row_flush(
    tmp_path: Path,
) -> None:
    """Replacing chunks should not autoflush dirty file metadata before reads."""

    def payload(*, title: str, content_hash: str) -> ObsidianNoteIndex:
        return ObsidianNoteIndex(
            note_id="autoflush-note",
            relative_path="Alexandria/Notes/Autoflush.md",
            alexandria_type=AlexandriaNoteType.CONTEXT,
            title=title,
            status="active",
            tags=["postgresql"],
            project="heterarchy-alexandria",
            source="test",
            content_hash=content_hash,
            frontmatter={"id": "autoflush-note", "title": title},
            body=f"# {title}\n\nBody",
            size_bytes=42,
            modified_at=datetime.now(UTC),
            chunks=[
                ObsidianChunkIndex(
                    chunk_index=0,
                    heading_path=None,
                    text=f"{title} body",
                    content_hash=content_hash,
                    token_count=2,
                )
            ],
            source_hash=None,
        )

    async def scenario() -> list[str]:
        database = Database(database_url=_database_url())
        session = database.session()
        statements: list[str] = []

        def record_statement(
            _connection, _cursor, statement, _parameters, *_args
        ) -> None:
            normalized = " ".join(str(statement).lower().split())
            if normalized.startswith("select obsidian_chunks"):
                statements.append("select_chunks")
            if normalized.startswith("update obsidian_files"):
                statements.append("update_file")

        event.listen(
            database.engine.sync_engine, "before_cursor_execute", record_statement
        )
        try:
            repository = create_obsidian_index_repositories(session=session)
            await repository.writes.upsert_note(
                payload(title="Initial", content_hash="hash-a")
            )
            await session.commit()
            statements.clear()

            await repository.writes.upsert_note(
                payload(title="Updated", content_hash="hash-b")
            )
            await session.commit()
            return statements
        finally:
            event.remove(
                database.engine.sync_engine, "before_cursor_execute", record_statement
            )
            await session.close()
            await database.shutdown()

    statements = anyio.run(scenario)

    assert "select_chunks" in statements
    assert "update_file" in statements
    assert statements.index("select_chunks") < statements.index("update_file")


def test_obsidian_reindex_reports_malformed_notes_and_continues(tmp_path: Path) -> None:
    """Malformed managed files must be observable without blocking valid notes."""

    async def scenario() -> tuple[int, list[str]]:
        database, session, service = await _service(tmp_path)
        root = tmp_path / "vault" / "Alexandria" / "Contexts" / "Projects"
        root.mkdir(parents=True)
        (root / "A Unterminated.md").write_text(
            "---\nid: ctx_unterminated\nalexandria_type: context\n",
            encoding="utf-8",
        )
        (root / "B Missing Id.md").write_text(
            "---\nalexandria_type: context\nscope: PROJECT\nproject: project-a\n"
            "---\n\n# Missing Id",
            encoding="utf-8",
        )
        (root / "C Valid.md").write_text(
            "---\nid: ctx_valid\nalexandria_type: context\nscope: PROJECT\n"
            "project: project-a\nstatus: current\n---\n\n# Valid",
            encoding="utf-8",
        )
        try:
            result = await service.vault.reindex()
        finally:
            await session.close()
            await database.shutdown()
        return result.files_indexed, [item.error_code for item in result.error_details]

    files_indexed, error_codes = anyio.run(scenario)

    assert files_indexed == 1
    assert error_codes == ["FRONTMATTER_PARSE_ERROR", "FRONTMATTER_PARSE_ERROR"]


def test_obsidian_reindex_rejects_duplicate_context_content(tmp_path: Path) -> None:
    """Rebuild must apply the same canonical body-signature dedupe as save."""

    async def scenario() -> tuple[int, list[str]]:
        database, session, service = await _service(tmp_path)
        root = tmp_path / "vault" / "Alexandria" / "Contexts" / "Projects"
        root.mkdir(parents=True)
        for note_id, title in (("ctx_first", "A First"), ("ctx_second", "B Second")):
            (root / f"{title}.md").write_text(
                "---\n"
                f"id: {note_id}\n"
                "alexandria_type: context\n"
                f"title: {title}\n"
                "scope: PROJECT\nproject: project-a\nstatus: current\n"
                "---\n\n# Shared\n\nidentical canonical body",
                encoding="utf-8",
            )
        try:
            result = await service.vault.reindex()
        finally:
            await session.close()
            await database.shutdown()
        return result.files_indexed, [item.error_code for item in result.error_details]

    files_indexed, error_codes = anyio.run(scenario)

    assert files_indexed == 1
    assert error_codes == ["DUPLICATE_CONTEXT_CONTENT"]


def test_obsidian_reindex_continues_after_one_index_write_failure(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """One PostgreSQL write failure must not hide later valid canonical notes."""

    async def scenario() -> tuple[int, list[str], str]:
        database = Database(database_url=_database_url())
        session = database.session()
        repository = create_obsidian_index_repositories(session=session)
        service = create_test_obsidian_runtime(
            repository=repository,
            vault_path=tmp_path / "vault",
        )
        root = tmp_path / "vault" / "Alexandria" / "Contexts" / "Projects"
        root.mkdir(parents=True)
        for note_id, title in (("ctx_fail", "A Fail"), ("ctx_valid", "B Valid")):
            (root / f"{title}.md").write_text(
                "---\n"
                f"id: {note_id}\n"
                "alexandria_type: context\n"
                "scope: PROJECT\nproject: project-a\nstatus: current\n"
                f"---\n\n# {title}",
                encoding="utf-8",
            )
        original_upsert = repository.writes.upsert_note

        async def fail_one(payload: ObsidianNoteIndex):
            if payload.note_id == "ctx_fail":
                raise ObsidianIndexWriteError("synthetic per-note failure")
            return await original_upsert(payload)

        monkeypatch.setattr(repository.writes, "upsert_note", fail_one)
        try:
            result = await service.vault.reindex()
            valid = await service.notes.reader.read_note("ctx_valid")
        finally:
            await session.close()
            await database.shutdown()
        return (
            result.files_indexed,
            [item.error_code for item in result.error_details],
            valid.note_id,
        )

    files_indexed, error_codes, valid_id = anyio.run(scenario)

    assert files_indexed == 1
    assert error_codes == ["INDEX_WRITE_FAILED"]
    assert valid_id == "ctx_valid"


def test_obsidian_reindex_classifies_source_read_failure_separately(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """Canonical source I/O failures must not be reported as index writes."""

    async def scenario() -> tuple[int, list[str], list[str], str]:
        database, session, service = await _service(tmp_path)
        root = tmp_path / "vault" / "Alexandria" / "Contexts" / "Projects"
        root.mkdir(parents=True)
        for note_id, title in (
            ("ctx_unavailable", "A Unavailable"),
            ("ctx_valid", "B Valid"),
        ):
            (root / f"{title}.md").write_text(
                "---\n"
                f"id: {note_id}\n"
                "alexandria_type: context\n"
                "scope: PROJECT\nproject: project-a\nstatus: current\n"
                f"---\n\n# {title}",
                encoding="utf-8",
            )
        original_indexer = vault_reindex.note_index_from_path

        def fail_one(path: Path, relative_path: str, alexandria_root: str):
            if path.name == "A Unavailable.md":
                raise OSError(35, "Resource deadlock avoided")
            return original_indexer(path, relative_path, alexandria_root)

        monkeypatch.setattr(
            vault_reindex,
            "note_index_from_path",
            fail_one,
        )
        try:
            result = await service.vault.reindex()
            valid = await service.notes.reader.read_note("ctx_valid")
        finally:
            await session.close()
            await database.shutdown()
        return (
            result.files_indexed,
            [item.error_code for item in result.error_details],
            [item.error_message for item in result.error_details],
            valid.note_id,
        )

    files_indexed, error_codes, error_messages, valid_id = anyio.run(scenario)

    assert files_indexed == 1
    assert error_codes == ["SOURCE_READ_FAILED"]
    assert error_messages == ["Canonical Markdown source could not be read"]
    assert valid_id == "ctx_valid"


def test_obsidian_reindex_clears_prior_read_error_for_unmanaged_markdown(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """A readable unmanaged file must not retain an earlier source-read error."""

    async def scenario() -> tuple[int, int, int, dict[str, int]]:
        database, session, service = await _service(tmp_path)
        root = tmp_path / "vault" / "Alexandria" / "Indexes"
        root.mkdir(parents=True)
        unmanaged_path = root / "Unmanaged.md"
        unmanaged_path.write_text(
            "# Unmanaged\n\nNo Alexandria frontmatter.\n",
            encoding="utf-8",
        )
        original_indexer = vault_reindex.note_index_from_path

        def fail_read(path: Path, relative_path: str, alexandria_root: str):
            raise OSError(35, "Resource deadlock avoided")

        monkeypatch.setattr(
            vault_reindex,
            "note_index_from_path",
            fail_read,
        )
        try:
            failed = await service.vault.reindex()
            failed_status = await service.vault.status()
            monkeypatch.setattr(
                vault_reindex,
                "note_index_from_path",
                original_indexer,
            )
            recovered = await service.vault.reindex()
            recovered_status = await service.vault.status()
        finally:
            await session.close()
            await database.shutdown()
        return (
            len(failed.error_details),
            failed_status.error_notes,
            recovered_status.error_notes,
            recovered.skip_reasons,
        )

    failed_errors, failed_error_notes, recovered_error_notes, skip_reasons = anyio.run(
        scenario
    )

    assert failed_errors == 1
    assert failed_error_notes == 1
    assert recovered_error_notes == 0
    assert skip_reasons == {"missing_alexandria_frontmatter": 1}


def test_obsidian_reindex_heals_interrupted_supersede(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """Canonical replacement survives a failed backlink write and heals on rebuild."""

    async def scenario() -> tuple[str, int, list[str], str, str]:
        database, session, service = await _service(tmp_path)
        try:
            original = await save_note(
                service.notes,
                build(
                    ObsidianSaveNote,
                    title="Original",
                    body="# Original\n\ninterrupted lifecycle original",
                    alexandria_type=AlexandriaNoteType.CONTEXT,
                    note_id="ctx_interrupted_original",
                    status="current",
                    project="project-a",
                    frontmatter={"scope": "PROJECT"},
                ),
            )

            async def fail_backlink(
                *,
                superseded_context_id: str,
                replacement_context_id: str,
            ) -> None:
                assert superseded_context_id == original.note_id
                assert replacement_context_id == "ctx_interrupted_replacement"
                raise OSError("synthetic canonical backlink failure")

            monkeypatch.setattr(
                service.context_lifecycle,
                "mark_superseded",
                fail_backlink,
            )
            error = ""
            try:
                await save_note(
                    service.notes,
                    build(
                        ObsidianSaveNote,
                        title="Replacement",
                        body="# Replacement\n\ninterrupted lifecycle replacement",
                        alexandria_type=AlexandriaNoteType.CONTEXT,
                        note_id="ctx_interrupted_replacement",
                        status="current",
                        project="project-a",
                        frontmatter={
                            "scope": "PROJECT",
                            "supersedes_context_id": original.note_id,
                        },
                    ),
                )
            except ObsidianValidationError as exc:
                error = str(exc)
            failed_status = await service.vault.status()
            monkeypatch.undo()
            rebuilt = await service.vault.reindex()
            original_after = await service.notes.reader.read_note(original.note_id)
            replacement_after = await service.notes.reader.read_note(
                "ctx_interrupted_replacement"
            )
        finally:
            await session.close()
            await database.shutdown()
        return (
            error,
            failed_status.error_notes,
            rebuilt.errors,
            original_after.status,
            replacement_after.status,
        )

    error, failed_errors, rebuild_errors, old_status, new_status = anyio.run(scenario)

    assert "INDEX_WRITE_FAILED" in error
    assert failed_errors == 1
    assert rebuild_errors == ()
    assert old_status == "superseded"
    assert new_status == "current"


def test_index_error_persistence_failure_does_not_mask_primary_failure(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A secondary diagnostic write must not replace the canonical save error."""

    async def scenario() -> tuple[str, bool]:
        database, session, service = await _service(tmp_path)
        repository = service.notes._repository

        async def fail_upsert(_payload: ObsidianNoteIndex):
            raise ObsidianIndexWriteError("synthetic primary index failure")

        async def fail_error_record(_error) -> None:
            raise RuntimeError("synthetic diagnostic persistence failure")

        monkeypatch.setattr(repository.writes, "upsert_note", fail_upsert)
        monkeypatch.setattr(repository.errors, "record_index_error", fail_error_record)
        path = "Alexandria/Contexts/Projects/Preserved.md"
        absolute_path = tmp_path / "vault" / path
        try:
            error = ""
            try:
                await save_note(
                    service.notes,
                    build(
                        ObsidianSaveNote,
                        title="Preserved",
                        body="# Preserved\n",
                        alexandria_type=AlexandriaNoteType.CONTEXT,
                        note_id="ctx_preserved",
                        relative_path=path,
                        project="project-a",
                        frontmatter={"scope": "PROJECT"},
                    ),
                )
            except ObsidianValidationError as exc:
                error = str(exc)
            return error, absolute_path.exists()
        finally:
            await session.close()
            await database.shutdown()

    caplog.set_level("ERROR")
    error, markdown_exists = anyio.run(scenario)

    assert error == "INDEX_WRITE_FAILED: canonical Markdown was preserved for reindex"
    assert markdown_exists is True
    assert "failed to persist Obsidian index error" in caplog.text


def test_obsidian_save_note_writes_markdown_and_reindexes(tmp_path: Path) -> None:
    """Saving a note should write canonical Markdown and make it searchable."""

    async def scenario() -> None:
        database, session, service = await _service(tmp_path)
        try:
            saved = await save_note(
                service.notes,
                build(
                    ObsidianSaveNote,
                    title="Web Research Skill",
                    body="# Web Research Skill\n\nSearch official sources before answering.",
                    alexandria_type=AlexandriaNoteType.SKILL,
                    note_id="skill_web_research",
                    tags=["research", "web-search"],
                    project="heterarchy-alexandria",
                    source="human",
                ),
            )
            hits = await service.notes.search(
                ObsidianSearchQuery(
                    query="official sources",
                    alexandria_type=AlexandriaNoteType.SKILL,
                    project=None,
                ),
                refresh=False,
            )
        finally:
            await session.close()
            await database.shutdown()

        note_path = tmp_path / "vault" / saved.relative_path
        assert note_path.exists()
        assert saved.relative_path == "Alexandria/Skills/Drafts/Web Research Skill.md"
        assert hits[0].note.note_id == "skill_web_research"

    anyio.run(scenario)


def test_obsidian_save_rejects_stale_agent_update(tmp_path: Path) -> None:
    """Only the first agent holding a matching content hash may replace a note."""

    async def scenario() -> tuple[str, str]:
        database, session, service = await _service(tmp_path)
        try:
            original = await save_note(
                service.notes,
                build(
                    ObsidianSaveNote,
                    title="Shared",
                    body="# Shared\n\noriginal",
                    alexandria_type=AlexandriaNoteType.SKILL,
                    note_id="skill_shared_cas",
                ),
            )
            first = await save_note(
                service.notes,
                build(
                    ObsidianSaveNote,
                    title="Shared",
                    body="# Shared\n\nagent one",
                    alexandria_type=AlexandriaNoteType.SKILL,
                    note_id=original.note_id,
                    relative_path=original.relative_path,
                    expected_content_hash=original.content_hash,
                ),
            )
            with pytest.raises(
                ObsidianWriteConflictError,
                match="OBSIDIAN_WRITE_CONFLICT",
            ):
                await save_note(
                    service.notes,
                    build(
                        ObsidianSaveNote,
                        title="Shared",
                        body="# Shared\n\nagent two",
                        alexandria_type=AlexandriaNoteType.SKILL,
                        note_id=original.note_id,
                        relative_path=original.relative_path,
                        expected_content_hash=original.content_hash,
                    ),
                )
            retained = await service.notes.reader.read_note(original.note_id)
            return first.content_hash, retained.body
        finally:
            await session.close()
            await database.shutdown()

    first_hash, retained_body = anyio.run(scenario)

    assert first_hash
    assert "agent one" in retained_body
    assert "agent two" not in retained_body


def test_upsert_by_id_cannot_replace_context_with_another_type(tmp_path: Path) -> None:
    """An id-only upsert of another type must leave the canonical Context intact."""

    async def scenario() -> tuple[ObsidianNote, ObsidianNote]:
        database, session, service = await _service(tmp_path)
        try:
            original = await save_note(
                service.notes,
                build(
                    ObsidianSaveNote,
                    title="Stable Context",
                    body="# Stable\n\ncross-type collision guard",
                    alexandria_type=AlexandriaNoteType.CONTEXT,
                    note_id="shared_stable_id",
                    project="project-a",
                    frontmatter={"scope": "PROJECT"},
                ),
            )
            request = ObsidianWriteNoteRequest(
                id=original.note_id,
                title="Colliding Skill",
                body="# Skill\n\nmust not replace Context",
                alexandria_type=AlexandriaNoteType.SKILL,
                match_by=ObsidianWriteMatchBy.NOTE_ID,
                upsert=True,
            )
            with pytest.raises(ObsidianIdentityConflictError):
                await service.notes.write_note(
                    request.to_write_command(ObsidianWriteMode.UPSERT)
                )
            return original, await service.notes.reader.read_note(original.note_id)
        finally:
            await session.close()
            await database.shutdown()

    original, retained = anyio.run(scenario)

    assert retained.alexandria_type == original.alexandria_type
    assert retained.relative_path == original.relative_path
    assert retained.content_hash == original.content_hash
    assert retained.body == original.body


def test_obsidian_context_save_scope_validation_returns_422(tmp_path: Path) -> None:
    """Context identity violations must use the API validation status contract."""
    del tmp_path
    with TestClient(
        app, base_url="http://localhost", raise_server_exceptions=False
    ) as client:
        response = client.post(
            "/obsidian/notes/create",
            json={
                "title": "Invalid Agent Context",
                "body": "# Invalid\n\nagent_id is intentionally absent",
                "alexandria_type": "context",
                "path": "Alexandria/Contexts/Projects/invalid-agent-context.md",
                "match_by": "path",
                "project": "project-a",
                "frontmatter": {"scope": "AGENT"},
            },
        )

    assert response.status_code == 422


def test_explicit_note_routes_return_outcome_and_structured_conflict(
    tmp_path: Path,
) -> None:
    """HTTP callers should receive stage visibility and machine-readable conflicts."""
    del tmp_path

    first_request = {
        "title": "Route First",
        "body": "# Route First\n\nretained",
        "alexandria_type": "skill",
        "id": "skill_route_first",
        "path": "Alexandria/Skills/Drafts/route-first.md",
        "match_by": "path",
    }
    second_request = {
        "title": "Route Second",
        "body": "# Route Second\n\nretained",
        "alexandria_type": "skill",
        "id": "skill_route_second",
        "path": "Alexandria/Skills/Drafts/route-second.md",
        "match_by": "path",
    }
    with TestClient(
        app, base_url="http://localhost", raise_server_exceptions=False
    ) as client:
        created = client.post("/obsidian/notes/create", json=first_request)
        updated_by_id = client.post(
            "/obsidian/notes/update",
            json={
                **first_request,
                "body": "# Route First\n\nupdated by id",
                "path": None,
                "match_by": "note_id",
                "expected_content_hash": created.json()["note"]["content_hash"],
            },
        )
        second = client.post("/obsidian/notes/create", json=second_request)
        conflict = client.post(
            "/obsidian/notes/update",
            json={
                **first_request,
                "title": "Ambiguous Route Update",
                "body": "# Ambiguous\n\nnot written",
                "path": second_request["path"],
                "match_by": "note_id",
            },
        )
        upserted_via_update = client.post(
            "/obsidian/notes/update",
            json={
                "title": "Route Upserted",
                "body": "# Route Upserted\n\ncreated via update upsert=true",
                "alexandria_type": "skill",
                "id": "skill_route_upserted",
                "path": "Alexandria/Skills/Drafts/route-upserted.md",
                "match_by": "path",
                "upsert": True,
            },
        )
        retired_upsert_route = client.post(
            "/obsidian/notes/upsert",
            json=first_request,
        )

    assert created.status_code == 201
    assert second.status_code == 201
    assert updated_by_id.status_code == 200
    assert updated_by_id.json()["operation"] == "updated"
    assert upserted_via_update.status_code == 200
    assert upserted_via_update.json()["operation"] == "created"
    assert upserted_via_update.json()["write_mode"] == "upsert"
    assert retired_upsert_route.status_code in {404, 405}
    assert created.json()["operation"] == "created"
    assert created.json()["pipeline"]["metadata_status"] == "indexed"
    assert created.json()["pipeline"]["graph_projection_status"] == "stale"
    assert conflict.status_code == 409
    assert conflict.json()["detail"] == {
        "error_code": "IDENTITY_CONFLICT",
        "operation": "update",
        "requested_note_id": "skill_route_first",
        "requested_path": "Alexandria/Skills/Drafts/route-second.md",
        "id_target_path": "Alexandria/Skills/Drafts/route-first.md",
        "path_target_id": "skill_route_second",
        "mutation_performed": False,
        "recommended_operation": "resolve_identity",
    }


def test_obsidian_roundtrips_memory_skill_prompt_after_postgres_rebuild(
    tmp_path: Path,
) -> None:
    """Canonical artifact notes should survive PostgreSQL index deletion and rebuild."""

    async def scenario() -> None:
        vault_path = tmp_path / "vault"
        memory_service = MemoryCompactService(
            repository=ObsidianMemoryCompactRepository(
                vault_path=vault_path,
                relative_dir="Alexandria/Memory Compacts",
                index_maintenance_coordinator=create_test_index_maintenance_coordinator(),
            ),
            source_reader=DeterministicCompactSourceReader(),
        )
        compact = await memory_service.create(
            build(
                MemoryCompactCreate,
                project="heterarchy-alexandria",
                covered_from=datetime(2026, 5, 25, tzinfo=UTC),
                covered_to=datetime(2026, 5, 26, tzinfo=UTC),
                markdown_body=(
                    "## Durable Decisions\n"
                    "- Obsidian remains canonical memory.\n\n"
                    "## Current State\n"
                    "- Obsidian canonical memory survives PostgreSQL index rebuild.\n\n"
                    "## Risks and Blockers\n"
                    "- No active risks or blockers are recorded.\n\n"
                    "## Next Actions\n"
                    "- Rebuild the PostgreSQL index as needed.\n\n"
                    "## Coverage\n"
                    "- covered_from: 2026-05-25T00:00:00+00:00\n"
                    "- covered_to: 2026-05-26T00:00:00+00:00\n"
                    "- project: heterarchy-alexandria\n\n"
                    "## Evidence Summary\n"
                    "- ctx-storage — Storage decision; detail_path: "
                    "/memory/contexts/ctx-storage."
                ),
                status=MemoryCompactStatus.CURRENT,
                source_refs=[
                    MemoryCompactSourceRefCreate(
                        source_type="context",
                        source_id="ctx-storage",
                        title="Storage decision",
                        detail_path="Alexandria/Contexts/Decisions/Storage.md",
                        source_hash=None,
                    )
                ],
            )
        )

        first_database = Database(
            database_url=_database_url(),
        )
        first_session = first_database.session()
        try:
            first_service = create_test_obsidian_runtime(
                repository=create_obsidian_index_repositories(session=first_session),
                vault_path=str(vault_path),
            )
            skill = await save_note(
                first_service.notes,
                build(
                    ObsidianSaveNote,
                    title="Browser Verification Skill",
                    body=(
                        "# Browser Verification Skill\n\n"
                        "Use deterministic browser checks and bounded waits."
                    ),
                    alexandria_type=AlexandriaNoteType.SKILL,
                    note_id="skill_browser_verification",
                    project="heterarchy-alexandria",
                    tags=["skill", "verification"],
                    source="import",
                    frontmatter={
                        "artifact_kind": "skill",
                        "skill_status": "draft",
                    },
                ),
            )
            prompt = await save_note(
                first_service.notes,
                build(
                    ObsidianSaveNote,
                    title="Release Review Prompt",
                    body=(
                        "# Release Review Prompt\n\n"
                        "Check changelog, tests, and rollback notes before release."
                    ),
                    alexandria_type=AlexandriaNoteType.PROMPT,
                    note_id="prompt_release_review",
                    project="heterarchy-alexandria",
                    tags=["prompt", "release"],
                    source="import",
                    frontmatter={
                        "artifact_kind": "prompt",
                        "prompt_kind": "template",
                    },
                ),
            )
        finally:
            await first_session.close()
            await first_database.shutdown()

        rebuild_database = Database(
            database_url=_database_url(),
        )
        rebuild_session = rebuild_database.session()
        try:
            rebuilt_service = create_test_obsidian_runtime(
                repository=create_obsidian_index_repositories(session=rebuild_session),
                vault_path=vault_path,
            )
            reindex = await rebuilt_service.vault.reindex()
            memory_hits = await rebuilt_service.notes.search(
                ObsidianSearchQuery(
                    query="canonical memory survives",
                    alexandria_type=AlexandriaNoteType.MEMORY_COMPACT,
                    project="heterarchy-alexandria",
                ),
                refresh=False,
            )
            skill_hits = await rebuilt_service.notes.search(
                ObsidianSearchQuery(
                    query="deterministic browser checks",
                    alexandria_type=AlexandriaNoteType.SKILL,
                    project=None,
                ),
                refresh=False,
            )
            prompt_hits = await rebuilt_service.notes.search(
                ObsidianSearchQuery(
                    query="rollback notes before release",
                    alexandria_type=AlexandriaNoteType.PROMPT,
                    project=None,
                ),
                refresh=False,
            )
            memory_note = await rebuilt_service.notes.reader.read_note_by_path(
                "Alexandria/Memory Compacts/"
                f"{compact.created_at.year:04d}/{compact.created_at.month:02d}/"
                f"{compact.id}.md"
            )
            skill_note = await rebuilt_service.notes.reader.read_note(skill.note_id)
            prompt_note = await rebuilt_service.notes.reader.read_note(prompt.note_id)
        finally:
            await rebuild_session.close()
            await rebuild_database.shutdown()

        assert reindex.files_indexed == 3
        assert memory_hits[0].note.note_id == compact.id
        assert skill_hits[0].note.note_id == "skill_browser_verification"
        assert prompt_hits[0].note.note_id == "prompt_release_review"
        assert memory_note.alexandria_type is AlexandriaNoteType.MEMORY_COMPACT
        assert memory_note.body.startswith("## Durable Decisions")
        assert skill_note.frontmatter["skill_status"] == "draft"
        assert prompt_note.frontmatter["prompt_kind"] == "template"

    anyio.run(scenario)


def test_obsidian_save_existing_default_path_reuses_note_id(tmp_path: Path) -> None:
    """Saving the same generated path twice should update instead of path-conflict."""

    async def scenario() -> None:
        database, session, service = await _service(tmp_path)
        try:
            first = await save_note(
                service.notes,
                build(
                    ObsidianSaveNote,
                    title="Repeatable Smoke",
                    body="# Repeatable Smoke\n\nfirst body",
                    alexandria_type=AlexandriaNoteType.JOB_PLAN,
                    tags=["smoke-test"],
                ),
            )
            second = await save_note(
                service.notes,
                build(
                    ObsidianSaveNote,
                    title="Repeatable Smoke",
                    body="# Repeatable Smoke\n\nsecond body",
                    alexandria_type=AlexandriaNoteType.JOB_PLAN,
                    tags=["smoke-test"],
                ),
            )
        finally:
            await session.close()
            await database.shutdown()

        assert second.note_id == first.note_id
        assert second.relative_path == first.relative_path
        assert "second body" in second.body

    anyio.run(scenario)


def test_explicit_note_write_updates_by_id_and_preserves_history(
    tmp_path: Path,
) -> None:
    """Explicit update-by-id should retain identity and advance server history."""

    async def scenario() -> None:
        database, session, service = await _service(tmp_path)
        try:
            created = await service.notes.write_note(
                ObsidianWriteNote(
                    write_mode=ObsidianWriteMode.CREATE,
                    match_by=ObsidianWriteMatchBy.PATH,
                    frontmatter_mode=ObsidianFrontmatterMode.MERGE,
                    note=build(
                        ObsidianSaveNote,
                        title="History Contract",
                        body="# History Contract\n\nfirst",
                        alexandria_type=AlexandriaNoteType.SKILL,
                        note_id="skill_history_contract",
                        relative_path="Alexandria/Skills/Drafts/history-contract.md",
                        source="human",
                        frontmatter={
                            "owner": "library-team",
                            "created_at": "2000-01-01T00:00:00Z",
                            "original_source": "forged",
                            "initial_content_hash": "forged",
                            "version": 99,
                        },
                    ),
                    provided_fields=None,
                )
            )
            generated_path_peer = await save_note(
                service.notes,
                build(
                    ObsidianSaveNote,
                    title="History Contract",
                    body="# Generated Path Peer\n\nmust remain separate",
                    alexandria_type=AlexandriaNoteType.SKILL,
                    note_id="skill_history_generated_peer",
                ),
            )
            updated = await service.notes.write_note(
                ObsidianWriteNote(
                    write_mode=ObsidianWriteMode.UPDATE,
                    match_by=ObsidianWriteMatchBy.NOTE_ID,
                    frontmatter_mode=ObsidianFrontmatterMode.MERGE,
                    note=build(
                        ObsidianSaveNote,
                        title="History Contract",
                        body="# History Contract\n\nsecond",
                        alexandria_type=AlexandriaNoteType.SKILL,
                        note_id=created.note.note_id,
                        source="mcp",
                        frontmatter={"reviewed": True},
                        expected_content_hash=created.note.content_hash,
                    ),
                    provided_fields=None,
                )
            )
            unchanged = await service.notes.write_note(
                ObsidianWriteNote(
                    write_mode=ObsidianWriteMode.UPDATE,
                    match_by=ObsidianWriteMatchBy.NOTE_ID,
                    note=build(
                        ObsidianSaveNote,
                        title="History Contract",
                        body="# History Contract\n\nsecond",
                        alexandria_type=AlexandriaNoteType.SKILL,
                        note_id=created.note.note_id,
                        source="mcp",
                        frontmatter={"reviewed": True},
                        expected_content_hash=updated.note.content_hash,
                    ),
                    provided_fields=None,
                )
            )
            peer_after = await service.notes.reader.read_note(
                generated_path_peer.note_id
            )
        finally:
            await session.close()
            await database.shutdown()

        created_frontmatter = created.note.frontmatter
        updated_frontmatter = updated.note.frontmatter
        assert created.operation is ObsidianWriteOperation.CREATED
        assert created_frontmatter["created_at"] != "2000-01-01T00:00:00Z"
        assert created_frontmatter["original_source"] == "human"
        assert created_frontmatter["initial_content_hash"] != "forged"
        assert created_frontmatter["version"] == 1
        assert updated.operation is ObsidianWriteOperation.UPDATED
        assert unchanged.operation is ObsidianWriteOperation.UNCHANGED
        assert updated.note.note_id == created.note.note_id
        assert updated.note.relative_path == created.note.relative_path
        assert updated_frontmatter["created_at"] == created_frontmatter["created_at"]
        assert updated_frontmatter["original_source"] == "human"
        assert (
            updated_frontmatter["initial_content_hash"]
            == created_frontmatter["initial_content_hash"]
        )
        assert (
            updated_frontmatter["previous_content_hash"]
            == created_frontmatter["content_hash"]
        )
        assert updated_frontmatter["version"] == 2
        assert updated_frontmatter["last_modified_by"] == "mcp"
        assert updated_frontmatter["owner"] == "library-team"
        assert updated_frontmatter["reviewed"] is True
        assert unchanged.note.frontmatter["version"] == 2
        assert unchanged.reindex_required is False
        assert "must remain separate" in peer_after.body

    anyio.run(scenario)


def test_explicit_note_write_rejects_identity_conflict_before_mutation(
    tmp_path: Path,
) -> None:
    """An id and path that select different notes must not mutate either note."""

    async def scenario() -> None:
        database, session, service = await _service(tmp_path)
        try:
            first = await save_note(
                service.notes,
                build(
                    ObsidianSaveNote,
                    title="First Identity",
                    body="# First\n\nretained first",
                    alexandria_type=AlexandriaNoteType.SKILL,
                    note_id="skill_identity_first",
                    relative_path="Alexandria/Skills/Drafts/first.md",
                ),
            )
            second = await save_note(
                service.notes,
                build(
                    ObsidianSaveNote,
                    title="Second Identity",
                    body="# Second\n\nretained second",
                    alexandria_type=AlexandriaNoteType.SKILL,
                    note_id="skill_identity_second",
                    relative_path="Alexandria/Skills/Drafts/second.md",
                ),
            )
            with pytest.raises(ObsidianIdentityConflictError) as caught:
                await service.notes.write_note(
                    ObsidianWriteNote(
                        write_mode=ObsidianWriteMode.UPDATE,
                        match_by=ObsidianWriteMatchBy.NOTE_ID,
                        note=build(
                            ObsidianSaveNote,
                            title="Ambiguous",
                            body="# Ambiguous\n\nshould never be written",
                            alexandria_type=AlexandriaNoteType.SKILL,
                            note_id=first.note_id,
                            relative_path=second.relative_path,
                        ),
                        provided_fields=None,
                    )
                )
            first_after = await service.notes.reader.read_note(first.note_id)
            second_after = await service.notes.reader.read_note(second.note_id)
        finally:
            await session.close()
            await database.shutdown()

        detail = caught.value.route_detail()
        assert detail["error_code"] == "IDENTITY_CONFLICT"
        assert detail["mutation_performed"] is False
        assert "retained first" in first_after.body
        assert "retained second" in second_after.body

    anyio.run(scenario)


def test_explicit_update_requires_existing_exact_target(tmp_path: Path) -> None:
    """Update-only mode should return a typed missing-target failure."""

    async def scenario() -> None:
        database, session, service = await _service(tmp_path)
        try:
            with pytest.raises(ObsidianWriteTargetNotFoundError):
                await service.notes.write_note(
                    ObsidianWriteNote(
                        write_mode=ObsidianWriteMode.UPDATE,
                        match_by=ObsidianWriteMatchBy.NOTE_ID,
                        note=build(
                            ObsidianSaveNote,
                            title="Missing",
                            body="# Missing\n\nno target",
                            alexandria_type=AlexandriaNoteType.SKILL,
                            note_id="skill_missing_explicit",
                        ),
                        provided_fields=None,
                    )
                )
        finally:
            await session.close()
            await database.shutdown()

    anyio.run(scenario)


def test_explicit_update_preserves_omitted_optional_fields(tmp_path: Path) -> None:
    """Presence-aware updates must not replace omitted metadata with API defaults."""

    async def scenario() -> None:
        database, session, service = await _service(tmp_path)
        try:
            created = await save_note(
                service.notes,
                build(
                    ObsidianSaveNote,
                    title="Presence Contract",
                    body="# Presence Contract\n\nfirst",
                    alexandria_type=AlexandriaNoteType.SKILL,
                    note_id="skill_presence_contract",
                    relative_path="Alexandria/Skills/Drafts/presence.md",
                    tags=("keep-me",),
                    status="reviewed",
                    project="heterarchy-alexandria",
                    source="human",
                ),
            )
            updated = await service.notes.write_note(
                ObsidianWriteNote(
                    write_mode=ObsidianWriteMode.UPDATE,
                    match_by=ObsidianWriteMatchBy.NOTE_ID,
                    provided_fields=frozenset(
                        {"title", "body", "alexandria_type", "id", "match_by"}
                    ),
                    note=build(
                        ObsidianSaveNote,
                        title=created.title,
                        body="# Presence Contract\n\nsecond",
                        alexandria_type=created.alexandria_type,
                        note_id=created.note_id,
                        expected_content_hash=created.content_hash,
                    ),
                )
            )
        finally:
            await session.close()
            await database.shutdown()

        assert updated.note.tags == ("keep-me",)
        assert updated.note.status == "reviewed"
        assert updated.note.project == "heterarchy-alexandria"
        assert updated.note.source == "human"

    anyio.run(scenario)


@pytest.mark.parametrize(
    ("match_by", "note_id", "relative_path"),
    [
        (ObsidianWriteMatchBy.NOTE_ID, None, "Alexandria/Skills/no-id.md"),
        (ObsidianWriteMatchBy.PATH, "skill_no_path", None),
    ],
)
def test_explicit_create_requires_its_exact_selector(
    tmp_path: Path,
    match_by: ObsidianWriteMatchBy,
    note_id: str | None,
    relative_path: str | None,
) -> None:
    """Create mode must validate its declared exact selector before mutation."""

    async def scenario() -> None:
        database, session, service = await _service(tmp_path)
        try:
            with pytest.raises(ObsidianValidationError):
                await service.notes.write_note(
                    ObsidianWriteNote(
                        write_mode=ObsidianWriteMode.CREATE,
                        match_by=match_by,
                        note=build(
                            ObsidianSaveNote,
                            title="Missing Selector",
                            body="# Missing Selector",
                            alexandria_type=AlexandriaNoteType.SKILL,
                            note_id=note_id,
                            relative_path=relative_path,
                        ),
                        provided_fields=None,
                    )
                )
            assert not list((tmp_path / "vault").rglob("*.md"))
        finally:
            await session.close()
            await database.shutdown()

    anyio.run(scenario)


def test_obsidian_read_rejects_indexed_note_missing_frontmatter(tmp_path: Path) -> None:
    """Read should not hide source Markdown corruption behind PostgreSQL index data."""

    async def scenario() -> None:
        database, session, service = await _service(tmp_path)
        try:
            saved = await save_note(
                service.notes,
                build(
                    ObsidianSaveNote,
                    title="Canonical Note",
                    body="# Canonical Note\n\nOriginal source.",
                    alexandria_type=AlexandriaNoteType.CONTEXT,
                    note_id="ctx_canonical",
                    frontmatter={"scope": "GLOBAL"},
                ),
            )
            note_path = tmp_path / "vault" / saved.relative_path
            note_path.write_text(
                "# Canonical Note\n\nfrontmatter removed", encoding="utf-8"
            )
            try:
                await service.notes.reader.read_note("ctx_canonical")
            except ObsidianValidationError as exc:
                message = str(exc)
            else:
                message = ""
        finally:
            await session.close()
            await database.shutdown()

        assert "missing Alexandria frontmatter" in message

    anyio.run(scenario)


def test_obsidian_vault_move_plan_blocks_overwrite(
    tmp_path: Path,
) -> None:
    """Dry-run move planning should reject overwrites before mutation."""

    async def scenario() -> tuple[str, str, bool]:
        database, session, service = await _service(tmp_path)
        try:
            source = await save_note(
                service.notes,
                build(
                    ObsidianSaveNote,
                    title="Move Source",
                    body="# Move Source\n\nSource body.",
                    alexandria_type=AlexandriaNoteType.CONTEXT,
                    note_id="ctx_move_source",
                    relative_path="Alexandria/Contexts/Projects/Move Source.md",
                    frontmatter={"scope": "GLOBAL"},
                ),
            )
            destination = await save_note(
                service.notes,
                build(
                    ObsidianSaveNote,
                    title="Move Destination",
                    body="# Move Destination\n\nDestination body.",
                    alexandria_type=AlexandriaNoteType.CONTEXT,
                    note_id="ctx_move_destination",
                    relative_path=(
                        "Alexandria/Contexts/Projects/organized/Move Source.md"
                    ),
                    frontmatter={"scope": "GLOBAL"},
                ),
            )
            plan = await service.moves.plan(
                ObsidianVaultMovePlanRequest(
                    moves=[
                        ObsidianVaultMoveRequest(
                            source_path=source.relative_path,
                            destination_path=destination.relative_path,
                            reason="organize loose note",
                        )
                    ]
                )
            )
            source_exists = (tmp_path / "vault" / source.relative_path).exists()
        finally:
            await session.close()
            await database.shutdown()
        return plan.status, plan.skipped[0].reason, source_exists

    status, skip_reason, source_exists = anyio.run(scenario)

    assert status == "blocked"
    assert skip_reason == "destination_exists"
    assert source_exists is True


def test_obsidian_vault_apply_moves_writes_reports_and_reindexes(
    tmp_path: Path,
) -> None:
    """Applying moves should preserve notes, write reports, and rebuild the index."""

    async def scenario() -> tuple[str, str, str, bool, bool, bool, int]:
        database, session, service = await _service(tmp_path)
        try:
            source = await save_note(
                service.notes,
                build(
                    ObsidianSaveNote,
                    title="Apply Source",
                    body="# Apply Source\n\nverification move marker.",
                    alexandria_type=AlexandriaNoteType.CONTEXT,
                    note_id="ctx_apply_source",
                    relative_path="Alexandria/Contexts/Projects/Apply Source.md",
                    project="heterarchy-alexandria",
                    frontmatter={"scope": "PROJECT"},
                ),
            )
            report = await service.moves.apply(
                ObsidianVaultMoveApplyRequest(
                    moves=[
                        ObsidianVaultMoveRequest(
                            source_path=source.relative_path,
                            destination_path=(
                                "Alexandria/Contexts/Projects/organized/Apply Source.md"
                            ),
                            reason="organize loose note",
                        )
                    ],
                    report_path="Alexandria/_Ops/Vault/Reports/apply-source-report",
                    verification_query="verification move marker",
                )
            )
            moved_note = await service.notes.reader.read_note_by_path(
                report.moved[0].destination_path
            )
            report_json = loads_json(
                (tmp_path / "vault" / report.report_json_path).read_bytes()
            )
        finally:
            await session.close()
            await database.shutdown()
        assert isinstance(report_json, dict)
        return (
            report.status,
            moved_note.note_id,
            report.verification.reindex_status,
            report.hard_delete_performed,
            (tmp_path / "vault" / source.relative_path).exists(),
            (tmp_path / "vault" / report.report_markdown_path).exists(),
            int(report_json["verification"]["verification_hits"]),
        )

    (
        status,
        note_id,
        reindex_status,
        hard_delete_performed,
        source_exists,
        markdown_report_exists,
        verification_hits,
    ) = anyio.run(scenario)

    assert status == "succeeded"
    assert note_id == "ctx_apply_source"
    assert reindex_status == "succeeded"
    assert hard_delete_performed is False
    assert source_exists is False
    assert markdown_report_exists is True
    assert verification_hits == 1


async def _save_movable_note(service: ObsidianRuntime) -> None:
    await save_note(
        service.notes,
        build(
            ObsidianSaveNote,
            title="Movable",
            body="# Movable\n",
            alexandria_type=AlexandriaNoteType.CONTEXT,
            note_id="ctx_movable",
            relative_path="Alexandria/Contexts/Old/Movable.md",
            project="heterarchy-alexandria",
            frontmatter={"scope": "PROJECT"},
        ),
    )


def _move_request(
    *moves: tuple[str, str], reindex: bool
) -> ObsidianVaultMoveApplyRequest:
    return ObsidianVaultMoveApplyRequest(
        moves=tuple(
            ObsidianVaultMoveRequest(
                source_path=f"Alexandria/{source}",
                destination_path=f"Alexandria/{destination}",
                reason="organize loose note",
            )
            for source, destination in moves
        ),
        report_path="Alexandria/_Ops/move-report",
        reindex=reindex,
        verification_query=None,
    )


@pytest.mark.parametrize(
    ("unsynced", "expected_syncs"),
    [("New", ["New"]), ("Old", ["New", "Old"])],
)
def test_obsidian_vault_apply_reports_no_success_when_a_move_cannot_be_synced(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    unsynced: str,
    expected_syncs: list[str],
) -> None:
    """New names are synced before old ones, and a failure leaves a current index."""
    syncs: list[str] = []

    def fail_sync(path: Path) -> None:
        syncs.append(path.name)
        if path.name == unsynced:
            raise OSError(f"synthetic directory fsync failure: {path.name}")

    async def scenario() -> str | None:
        database, session, service = await _service(tmp_path)
        try:
            await _save_movable_note(service)
            monkeypatch.setattr(
                obsidian_vault_move_service, "sync_directory", fail_sync
            )
            with pytest.raises(OSError, match="synthetic directory fsync failure"):
                await service.moves.apply(
                    _move_request(
                        ("Contexts/Old/Movable.md", "Contexts/New/Movable.md"),
                        reindex=True,
                    )
                )
            # Reading through the service would repair a stale row and hide it.
            return await session.scalar(
                select(ObsidianFileORM.relative_path).where(
                    ObsidianFileORM.note_id == "ctx_movable"
                )
            )
        finally:
            await session.close()
            await database.shutdown()

    indexed_path = anyio.run(scenario)

    assert syncs == expected_syncs
    assert indexed_path == "Alexandria/Contexts/New/Movable.md"
    assert (tmp_path / "vault/Alexandria/Contexts/New/Movable.md").exists()
    assert not (tmp_path / "vault/Alexandria/_Ops/move-report.md").exists()


@pytest.mark.parametrize("second_destination", ["A/./K.md", "A/k.md"])
def test_obsidian_vault_apply_keeps_both_notes_when_destinations_name_one_file(
    tmp_path: Path, second_destination: str
) -> None:
    """Two spellings of one destination must not let one move replace the other."""
    root = tmp_path / "vault" / "Alexandria"

    async def scenario() -> None:
        database, session, service = await _service(tmp_path)
        root.mkdir(parents=True)
        (root / "X.md").write_text("first", encoding="utf-8")
        (root / "Y.md").write_text("second", encoding="utf-8")
        try:
            await service.moves.apply(
                _move_request(
                    ("X.md", "A/K.md"), ("Y.md", second_destination), reindex=False
                )
            )
        finally:
            await session.close()
            await database.shutdown()

    anyio.run(scenario)

    notes = [*root.glob("*.md"), *root.glob("A/*.md")]
    assert sorted(path.read_text(encoding="utf-8") for path in notes) == [
        "first",
        "second",
    ]


def test_obsidian_vault_apply_skips_a_destination_created_while_it_waits(
    tmp_path: Path,
) -> None:
    """A note created before the move owns the vault must survive the move."""
    root = tmp_path / "vault" / "Alexandria"

    async def scenario() -> list[str]:
        coordinator = create_test_index_maintenance_coordinator()
        database, session, service = await _service(tmp_path, coordinator=coordinator)
        root.mkdir(parents=True)
        (root / "X.md").write_text("moved", encoding="utf-8")
        try:
            with anyio.fail_after(5):
                async with coordinator.operation("note_write"):
                    move = asyncio.create_task(
                        service.moves.apply(
                            _move_request(("X.md", "K.md"), reindex=False)
                        )
                    )
                    while coordinator._local_state._waiting_exclusive_count == 0:
                        await asyncio.sleep(0)
                    (root / "K.md").write_text("created", encoding="utf-8")
                report = await move
        finally:
            await session.close()
            await database.shutdown()
        assert report.status == "failed"
        return [skip.reason for skip in report.skipped]

    assert anyio.run(scenario) == ["destination_exists"]
    assert (root / "K.md").read_text(encoding="utf-8") == "created"
    assert (root / "X.md").read_text(encoding="utf-8") == "moved"


def test_obsidian_vault_apply_reindexes_before_a_queued_writer_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A writer queued behind the move must not turn a finished move into a conflict."""

    async def scenario() -> tuple[str, str, str]:
        loop = asyncio.get_running_loop()
        coordinator = create_test_index_maintenance_coordinator()
        database, session, service = await _service(tmp_path, coordinator=coordinator)
        moving = asyncio.Event()
        move_returned = asyncio.Event()
        writer_queued = threading.Event()

        def hold_move_until_writer_queues(path: Path) -> None:
            loop.call_soon_threadsafe(moving.set)
            assert writer_queued.wait(timeout=5)

        async def writer() -> None:
            await moving.wait()
            writer_queued.set()
            async with coordinator.write_operation("note_write"):
                await move_returned.wait()

        try:
            await _save_movable_note(service)
            monkeypatch.setattr(
                obsidian_vault_move_service,
                "sync_directory",
                hold_move_until_writer_queues,
            )
            async with asyncio.timeout(10), asyncio.TaskGroup() as group:
                group.create_task(writer())
                report = await service.moves.apply(
                    _move_request(
                        ("Contexts/Old/Movable.md", "Contexts/New/Movable.md"),
                        reindex=True,
                    )
                )
                move_returned.set()
            note = await service.notes.reader.read_note("ctx_movable")
            return report.status, report.verification.reindex_status, note.relative_path
        finally:
            await session.close()
            await database.shutdown()

    assert anyio.run(scenario) == (
        "succeeded",
        "succeeded",
        "Alexandria/Contexts/New/Movable.md",
    )


def test_vault_move_waits_for_an_edit_of_the_same_compact(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A compact edit must not recreate the path that a move just emptied."""
    vault_path = tmp_path / "vault"
    compact_dir = vault_path / "Alexandria" / "Memory Compacts"
    edit_writing = threading.Event()
    finish_edit = threading.Event()
    replace_file = os.replace

    def hold_edit_before_replace(source: str | Path, destination: str | Path) -> None:
        if str(source).endswith(".tmp"):
            edit_writing.set()
            assert finish_edit.wait(timeout=5)
        replace_file(source, destination)

    async def scenario() -> None:
        coordinator = create_test_index_maintenance_coordinator(
            allow_concurrent_writes=True
        )
        database, session, service = await _service(tmp_path, coordinator=coordinator)
        repository = ObsidianMemoryCompactRepository(
            vault_path=vault_path,
            relative_dir="Alexandria/Memory Compacts",
            index_maintenance_coordinator=coordinator,
        )
        compact = await MemoryCompactService(
            repository=repository,
            source_reader=DeterministicCompactSourceReader(),
        ).create(
            build(
                MemoryCompactCreate,
                project="heterarchy-alexandria",
                covered_from=datetime(2026, 5, 25, tzinfo=UTC),
                covered_to=datetime(2026, 5, 26, tzinfo=UTC),
                markdown_body="Draft before the edit.",
                status=MemoryCompactStatus.DRAFT,
                source_refs=[],
            )
        )
        note = next(compact_dir.rglob("*.md"))
        monkeypatch.setattr(os, "replace", hold_edit_before_replace)
        try:
            async with asyncio.timeout(10):
                edit = asyncio.create_task(
                    repository.edit_draft(
                        compact.id, "Edited draft.", compact_state_hash(compact)
                    )
                )
                assert await asyncio.to_thread(edit_writing.wait, 5)
                move = asyncio.create_task(
                    service.moves.apply(
                        _move_request(
                            (
                                str(note.relative_to(vault_path / "Alexandria")),
                                f"Memory Compacts/Archive/{note.name}",
                            ),
                            reindex=False,
                        )
                    )
                )
                while (
                    not (compact_dir / "Archive" / note.name).exists()
                    and coordinator._local_state._waiting_exclusive_count == 0
                ):
                    await asyncio.sleep(0)
                finish_edit.set()
                await asyncio.gather(edit, move)
        finally:
            finish_edit.set()
            await session.close()
            await database.shutdown()

    anyio.run(scenario)

    notes = list(compact_dir.rglob("*.md"))
    assert [path.parent.name for path in notes] == ["Archive"]
    assert "Edited draft." in notes[0].read_text(encoding="utf-8")


def test_obsidian_vault_apply_preflights_report_before_moves(
    tmp_path: Path,
) -> None:
    """Report destination conflicts should fail before any vault mutation."""

    async def scenario() -> tuple[bool, bool]:
        database, session, service = await _service(tmp_path)
        try:
            source = await save_note(
                service.notes,
                build(
                    ObsidianSaveNote,
                    title="Preflight Source",
                    body="# Preflight Source\n\nmust stay put.",
                    alexandria_type=AlexandriaNoteType.CONTEXT,
                    note_id="ctx_preflight_source",
                    relative_path=("Alexandria/Contexts/Projects/Preflight Source.md"),
                    frontmatter={"scope": "GLOBAL"},
                ),
            )
            report_path = (
                tmp_path
                / "vault"
                / "Alexandria"
                / "_Ops"
                / "Vault"
                / "Reports"
                / "preflight-report.md"
            )
            report_path.parent.mkdir(parents=True, exist_ok=True)
            report_path.write_text("existing report", encoding="utf-8")

            try:
                await service.moves.apply(
                    ObsidianVaultMoveApplyRequest(
                        moves=[
                            ObsidianVaultMoveRequest(
                                source_path=source.relative_path,
                                destination_path=(
                                    "Alexandria/Contexts/Projects/organized/"
                                    "Preflight Source.md"
                                ),
                                reason="organize loose note",
                            )
                        ],
                        report_path="Alexandria/_Ops/Vault/Reports/preflight-report",
                        verification_query=None,
                    )
                )
            except ObsidianValidationError as exc:
                assert str(exc) == "vault move report destination exists"
            else:
                raise AssertionError("report preflight conflict did not fail")
        finally:
            await session.close()
            await database.shutdown()

        return (
            (tmp_path / "vault" / source.relative_path).exists(),
            (
                tmp_path
                / "vault"
                / "Alexandria/Contexts/Projects/organized/Preflight Source.md"
            ).exists(),
        )

    source_exists, destination_exists = anyio.run(scenario)

    assert source_exists is True
    assert destination_exists is False


def test_obsidian_indexer_skips_ops_chunks_while_indexing_files_and_edges(
    tmp_path: Path,
) -> None:
    """Operational _Ops notes must index file metadata and graph edges with zero chunks."""
    from app.obsidian.infrastructure.models.obsidian_index_models import (
        ObsidianEdgeORM,
        ObsidianFileORM,
    )

    async def scenario() -> tuple[int, int, int, int]:
        database, session, prefixed_service = await _service(
            tmp_path / "prefixed",
            alexandria_root="Alexandria",
        )
        try:
            await save_note(
                prefixed_service.notes,
                build(
                    ObsidianSaveNote,
                    title="Target Note",
                    body="# Target Note\n\nRecallable target.",
                    alexandria_type=AlexandriaNoteType.JOB_PLAN,
                    note_id="ops_target_note",
                    relative_path="Alexandria/Indexes/Target Note.md",
                ),
            )
            await save_note(
                prefixed_service.notes,
                build(
                    ObsidianSaveNote,
                    title="Ops Report",
                    body="# Ops Report\n\nLinks to [[Alexandria/Indexes/Target Note]].",
                    alexandria_type=AlexandriaNoteType.IMPLEMENTATION_HISTORY,
                    note_id="ops_prefixed_report",
                    relative_path="Alexandria/_Ops/Reports/ops-report.md",
                ),
            )
            prefixed_file = await session.get(ObsidianFileORM, "ops_prefixed_report")
            prefixed_chunks = (
                await session.scalars(
                    select(ObsidianChunkORM).where(
                        ObsidianChunkORM.note_id == "ops_prefixed_report"
                    )
                )
            ).all()
            prefixed_edges = (
                await session.scalars(
                    select(ObsidianEdgeORM).where(
                        ObsidianEdgeORM.source_note_id == "ops_prefixed_report"
                    )
                )
            ).all()
            target_chunks = (
                await session.scalars(
                    select(ObsidianChunkORM).where(
                        ObsidianChunkORM.note_id == "ops_target_note"
                    )
                )
            ).all()
            assert prefixed_file is not None
        finally:
            await session.close()
            await database.shutdown()

        root_db, root_session, root_service = await _service(
            tmp_path / "root",
            alexandria_root=".",
        )
        try:
            await save_note(
                root_service.notes,
                build(
                    ObsidianSaveNote,
                    title="Root Ops Report",
                    body="# Root Ops Report\n\nVault-root operational transcript.",
                    alexandria_type=AlexandriaNoteType.IMPLEMENTATION_HISTORY,
                    note_id="ops_root_report",
                    relative_path="_Ops/Transcripts/root-report.md",
                ),
            )
            root_chunks = (
                await root_session.scalars(
                    select(ObsidianChunkORM).where(
                        ObsidianChunkORM.note_id == "ops_root_report"
                    )
                )
            ).all()
        finally:
            await root_session.close()
            await root_db.shutdown()

        return (
            len(prefixed_chunks),
            len(prefixed_edges),
            len(target_chunks),
            len(root_chunks),
        )

    prefixed_chunk_count, prefixed_edge_count, target_chunk_count, root_chunk_count = (
        anyio.run(scenario)
    )
    assert prefixed_chunk_count == 0
    assert prefixed_edge_count == 1
    assert target_chunk_count >= 1
    assert root_chunk_count == 0
