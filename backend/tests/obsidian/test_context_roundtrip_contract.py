"""Canonical Context lifecycle and round-trip regression contracts."""

from __future__ import annotations

import os
from datetime import UTC, datetime
from pathlib import Path

import anyio
from pytest import MonkeyPatch
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.memory.application.integration.obsidian_context_read_mapper import (
    context_record_from_obsidian_note,
)
from app.memory.domain.entities.context_read_models import ContextRecord
from app.memory.domain.event_enum.context_enums import ContextKind
from app.memory.infrastructure.models.context_models import ContextChangeLogORM
from app.memory.infrastructure.repositories.contexts.change_log.obsidian_context_change_recorder import (
    record_obsidian_context_change,
)
from app.obsidian.application.notes.obsidian_note_indexer import note_index_from_path
from app.obsidian.domain.contracts.obsidian_contracts import (
    ObsidianNoteIndex,
    ObsidianSaveNote,
)
from app.obsidian.domain.entities.obsidian_note import ObsidianNote
from app.obsidian.domain.event_enum.obsidian_enums import AlexandriaNoteType
from app.obsidian.infrastructure.models.obsidian_index_models import (
    ObsidianChunkORM,
    ObsidianEdgeORM,
    ObsidianFileORM,
)
from app.obsidian.infrastructure.repositories.obsidian_index_repository import (
    create_obsidian_index_repositories,
)
from app.platform.composition.obsidian import ObsidianRuntime, create_obsidian_runtime
from app.shared.exceptions.obsidian_exceptions import (
    ObsidianIndexWriteError,
    ObsidianValidationError,
)
from app.shared.infrastructure.database import Database

NESTED_METADATA = (
    b"custom_metadata:\n"
    b"  owner: alexandria-user\n"
    b"  stages:\n"
    b"    - name: alpha\n"
    b"      flags:\n"
    b"        enabled: true\n"
)


def _database_url() -> str:
    return os.environ["DATABASE_URL"]


async def _service(tmp_path: Path) -> tuple[Database, AsyncSession, ObsidianRuntime]:
    database = Database(database_url=_database_url(), create_schema=True)
    await database.initialize()
    session = database.session()
    service = create_obsidian_runtime(
        repository=create_obsidian_index_repositories(session=session),
        vault_path=str(tmp_path / "vault"),
        alexandria_root="Alexandria",
    )
    return database, session, service


def _context_save(
    note_id: str,
    title: str,
    body: str,
    frontmatter: dict[str, str],
) -> ObsidianSaveNote:
    return ObsidianSaveNote(
        title=title,
        body=body,
        alexandria_type=AlexandriaNoteType.CONTEXT,
        note_id=note_id,
        status="current",
        project="project-a",
        frontmatter={"scope": "PROJECT", **frontmatter},
    )


def _inject_nested_metadata(path: Path) -> None:
    document = path.read_bytes()
    closing_delimiter = document.find(b"---\n", len(b"---\n"))
    assert closing_delimiter > 0
    path.write_bytes(
        document[:closing_delimiter] + NESTED_METADATA + document[closing_delimiter:]
    )


def _write_context(path: Path, note_id: str, title: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "---\n"
        f"id: {note_id}\n"
        "alexandria_type: context\n"
        f"title: {title}\n"
        "scope: PROJECT\n"
        "project: project-a\n"
        "status: current\n"
        "---\n\n"
        f"# {title}\n\n{note_id} durable content\n",
        encoding="utf-8",
    )


def test_three_node_supersede_chain_survives_reindex_with_bidirectional_links(
    tmp_path: Path,
) -> None:
    """A<-B<-C must retain both links on B and correct lifecycle states."""

    async def scenario() -> tuple[ObsidianNote, ObsidianNote, ObsidianNote, list[str]]:
        database, session, service = await _service(tmp_path)
        try:
            await service.notes.save_note(
                _context_save("ctx_a", "Context A", "# A\n\nfirst revision", {})
            )
            await service.notes.save_note(
                _context_save(
                    "ctx_b",
                    "Context B",
                    "# B\n\nsecond revision",
                    {"supersedes_context_id": "ctx_a"},
                )
            )
            await service.notes.save_note(
                _context_save(
                    "ctx_c",
                    "Context C",
                    "# C\n\nthird revision",
                    {"supersedes_context_id": "ctx_b"},
                )
            )
            rebuilt = await service.vault.reindex()
            return (
                await service.notes.reader.read_note("ctx_a"),
                await service.notes.reader.read_note("ctx_b"),
                await service.notes.reader.read_note("ctx_c"),
                rebuilt.errors,
            )
        finally:
            await session.close()
            await database.shutdown()

    first, middle, current, errors = anyio.run(scenario)

    assert errors == ()
    assert first.status == "superseded"
    assert first.frontmatter["superseded_by_context_id"] == "ctx_b"
    assert middle.status == "superseded"
    assert middle.frontmatter["supersedes_context_id"] == "ctx_a"
    assert middle.frontmatter["superseded_by_context_id"] == "ctx_c"
    assert current.status == "current"
    assert current.frontmatter["supersedes_context_id"] == "ctx_b"


def test_reindex_quarantines_dangling_superseded_by_as_invalid_supersede(
    tmp_path: Path,
) -> None:
    """A dangling canonical backlink must be isolated with a structured code."""

    async def scenario() -> tuple[int, list[tuple[str, str | None, str]]]:
        database, session, service = await _service(tmp_path)
        path = (
            tmp_path
            / "vault"
            / "Alexandria"
            / "Contexts"
            / "Projects"
            / "Dangling Backlink.md"
        )
        _write_context(path, "ctx_dangling_backlink", "Dangling Backlink")
        text = path.read_text(encoding="utf-8").replace(
            "status: current\n",
            "status: superseded\nsuperseded_by_context_id: ctx_absent\n",
        )
        path.write_text(text, encoding="utf-8")
        try:
            rebuilt = await service.vault.reindex()
            details = [
                (item.error_code, item.context_id, item.note_path)
                for item in rebuilt.error_details
            ]
            return rebuilt.files_indexed, details
        finally:
            await session.close()
            await database.shutdown()

    indexed, details = anyio.run(scenario)

    assert indexed == 0
    assert details == [
        (
            "INVALID_SUPERSEDE",
            "ctx_dangling_backlink",
            "Alexandria/Contexts/Projects/Dangling Backlink.md",
        )
    ]


def test_archive_preserves_nested_unknown_yaml_bytes(tmp_path: Path) -> None:
    """Archiving may patch owned scalars but must not rewrite unknown YAML."""

    async def scenario() -> bytes:
        database, session, service = await _service(tmp_path)
        try:
            saved = await service.notes.save_note(
                _context_save(
                    "ctx_archive_metadata",
                    "Archive Metadata",
                    "# Archive\n\nunknown metadata contract",
                    {},
                )
            )
            path = tmp_path / "vault" / saved.relative_path
            _inject_nested_metadata(path)
            await service.vault.reindex()
            await service.context_lifecycle.archive(saved.note_id)
            return path.read_bytes()
        finally:
            await session.close()
            await database.shutdown()

    archived_document = anyio.run(scenario)

    assert NESTED_METADATA in archived_document


def test_supersede_preserves_nested_unknown_yaml_bytes(tmp_path: Path) -> None:
    """Writing a replacement must preserve unknown YAML on the old Context."""

    async def scenario() -> bytes:
        database, session, service = await _service(tmp_path)
        try:
            original = await service.notes.save_note(
                _context_save(
                    "ctx_supersede_metadata",
                    "Supersede Metadata",
                    "# Original\n\nunknown metadata contract",
                    {},
                )
            )
            original_path = tmp_path / "vault" / original.relative_path
            _inject_nested_metadata(original_path)
            await service.vault.reindex()
            await service.notes.save_note(
                _context_save(
                    "ctx_supersede_metadata_replacement",
                    "Supersede Metadata Replacement",
                    "# Replacement\n\nnew canonical revision",
                    {"supersedes_context_id": original.note_id},
                )
            )
            return original_path.read_bytes()
        finally:
            await session.close()
            await database.shutdown()

    superseded_document = anyio.run(scenario)

    assert NESTED_METADATA in superseded_document


def test_explicit_supersede_links_existing_contexts_idempotently(
    tmp_path: Path,
) -> None:
    """Explicit lifecycle linking must preserve content and be retry-safe."""

    async def scenario() -> tuple[
        ObsidianNote,
        ObsidianNote,
        ObsidianNote,
        ObsidianNote,
        list[str],
    ]:
        database, session, service = await _service(tmp_path)
        try:
            original = await service.notes.save_note(
                _context_save(
                    "ctx_explicit_original",
                    "Explicit Original",
                    "# Original\n\noriginal body must remain durable",
                    {},
                )
            )
            replacement = await service.notes.save_note(
                _context_save(
                    "ctx_explicit_replacement",
                    "Explicit Replacement",
                    "# Replacement\n\nreplacement body must remain durable",
                    {},
                )
            )
            first_old, first_new = await service.context_lifecycle.supersede(
                original.note_id,
                replacement.note_id,
            )
            second_old, second_new = await service.context_lifecycle.supersede(
                original.note_id,
                replacement.note_id,
            )
            rebuilt = await service.vault.reindex()
            return first_old, first_new, second_old, second_new, rebuilt.errors
        finally:
            await session.close()
            await database.shutdown()

    first_old, first_new, second_old, second_new, errors = anyio.run(scenario)

    assert errors == ()
    assert first_old.status == "superseded"
    assert first_old.frontmatter["superseded_by_context_id"] == first_new.note_id
    assert first_new.status == "current"
    assert first_new.frontmatter["supersedes_context_id"] == first_old.note_id
    assert "original body must remain durable" in first_old.body
    assert "replacement body must remain durable" in first_new.body
    assert first_old.frontmatter["version"] == 2
    assert first_new.frontmatter["version"] == 2
    assert second_old.frontmatter["version"] == first_old.frontmatter["version"]
    assert second_new.frontmatter["version"] == first_new.frontmatter["version"]


def test_explicit_supersede_rejects_conflicting_existing_relation(
    tmp_path: Path,
) -> None:
    """An explicit second replacement must not alter the completed relation."""

    async def scenario() -> tuple[str, ObsidianNote, ObsidianNote]:
        database, session, service = await _service(tmp_path)
        try:
            for note_id, title in (
                ("ctx_conflict_old", "Conflict Old"),
                ("ctx_conflict_first", "Conflict First"),
                ("ctx_conflict_second", "Conflict Second"),
            ):
                await service.notes.save_note(
                    _context_save(note_id, title, f"# {title}\n\ndurable body", {})
                )
            await service.context_lifecycle.supersede(
                "ctx_conflict_old",
                "ctx_conflict_first",
            )
            error = ""
            try:
                await service.context_lifecycle.supersede(
                    "ctx_conflict_old",
                    "ctx_conflict_second",
                )
            except ObsidianValidationError as exc:
                error = str(exc)
            return (
                error,
                await service.notes.reader.read_note("ctx_conflict_old"),
                await service.notes.reader.read_note("ctx_conflict_second"),
            )
        finally:
            await session.close()
            await database.shutdown()

    error, old, rejected_replacement = anyio.run(scenario)

    assert "INVALID_SUPERSEDE" in error
    assert old.frontmatter["superseded_by_context_id"] == "ctx_conflict_first"
    assert rejected_replacement.frontmatter.get("supersedes_context_id") is None
    assert rejected_replacement.status == "current"


def test_context_kind_and_aware_timestamps_survive_save_reindex_read(
    tmp_path: Path,
) -> None:
    """Canonical kind and aware timestamps must survive the full round trip."""
    created_at = datetime(2026, 7, 20, 1, 2, 3, tzinfo=UTC)
    updated_at = datetime(2026, 7, 21, 4, 5, 6, tzinfo=UTC)

    async def scenario() -> tuple[ContextRecord, list[str]]:
        database, session, service = await _service(tmp_path)
        try:
            saved = await service.notes.save_note(
                _context_save(
                    "ctx_handoff_roundtrip",
                    "Handoff Roundtrip",
                    "# Handoff\n\nrestore exact canonical metadata",
                    {
                        "context_kind": "HANDOFF",
                        "created_at": created_at.isoformat(),
                        "updated_at": updated_at.isoformat(),
                    },
                )
            )
            rebuilt = await service.vault.reindex()
            reread = await service.notes.reader.read_note(saved.note_id)
            return context_record_from_obsidian_note(reread), rebuilt.errors
        finally:
            await session.close()
            await database.shutdown()

    record, errors = anyio.run(scenario)

    assert errors == ()
    assert record.kind is ContextKind.HANDOFF
    assert record.created_at == created_at
    assert record.updated_at == updated_at
    assert record.created_at.utcoffset() is not None
    assert record.updated_at.utcoffset() is not None


def test_new_context_save_rejects_missing_explicit_scope(tmp_path: Path) -> None:
    """New canonical Context writes must not infer a missing scope."""

    async def scenario() -> tuple[str, bool]:
        database, session, service = await _service(tmp_path)
        expected_path = (
            tmp_path
            / "vault"
            / "Alexandria"
            / "Contexts"
            / "Projects"
            / "Missing Scope.md"
        )
        try:
            error = ""
            try:
                await service.notes.save_note(
                    ObsidianSaveNote(
                        title="Missing Scope",
                        body="# Missing Scope\n\ninvalid inferred identity",
                        alexandria_type=AlexandriaNoteType.CONTEXT,
                        note_id="ctx_missing_explicit_scope",
                        status="current",
                        project="project-a",
                    )
                )
            except ObsidianValidationError as exc:
                error = str(exc)
            return error, expected_path.exists()
        finally:
            await session.close()
            await database.shutdown()

    error, canonical_file_exists = anyio.run(scenario)

    assert "INVALID_SCOPE" in error
    assert canonical_file_exists is False


def test_repository_nested_transaction_recovers_after_sqlalchemy_error(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """One SQLAlchemy write error must not poison the next note upsert."""

    async def scenario() -> tuple[str, str]:
        database = Database(database_url=_database_url(), create_schema=True)
        await database.initialize()
        session = database.session()
        repository = create_obsidian_index_repositories(session=session)
        root = tmp_path / "vault" / "Alexandria" / "Contexts" / "Projects"
        failed_path = root / "A Failed.md"
        valid_path = root / "B Valid.md"
        _write_context(failed_path, "ctx_sqlalchemy_failed", "A Failed")
        _write_context(valid_path, "ctx_sqlalchemy_valid", "B Valid")
        failed_payload = note_index_from_path(
            failed_path,
            "Alexandria/Contexts/Projects/A Failed.md",
            alexandria_root="Alexandria",
        )
        valid_payload = note_index_from_path(
            valid_path,
            "Alexandria/Contexts/Projects/B Valid.md",
            alexandria_root="Alexandria",
        )
        assert failed_payload is not None
        assert valid_payload is not None
        original_upsert = repository.writes._upsert_note

        async def fail_one(payload: ObsidianNoteIndex) -> ObsidianNote:
            if payload.note_id == failed_payload.note_id:
                raise SQLAlchemyError("synthetic nested transaction failure")
            return await original_upsert(payload)

        monkeypatch.setattr(repository.writes, "_upsert_note", fail_one)
        try:
            error = ""
            try:
                await repository.writes.upsert_note(failed_payload)
            except ObsidianIndexWriteError as exc:
                error = str(exc)
            indexed = await repository.writes.upsert_note(valid_payload)
            return error, indexed.note_id
        finally:
            await session.close()
            await database.shutdown()

    error, indexed_note_id = anyio.run(scenario)

    assert "failed to index Obsidian note" in error
    assert indexed_note_id == "ctx_sqlalchemy_valid"


def test_repository_savepoint_rolls_back_partial_index_and_context_change(
    tmp_path: Path,
) -> None:
    """A failure after flushed index and change-log writes rolls them all back."""

    async def scenario() -> tuple[
        str,
        bool,
        int,
        int,
        int,
        int,
        str,
        tuple[bool, int, int, int],
    ]:
        database = Database(database_url=_database_url(), create_schema=True)
        await database.initialize()
        session = database.session()
        root = tmp_path / "vault" / "Alexandria" / "Contexts" / "Projects"
        failed_path = root / "A Partial Failure.md"
        valid_path = root / "B Valid After Failure.md"
        _write_context(failed_path, "ctx_partial_failure", "Partial Failure")
        failed_path.write_text(
            failed_path.read_text(encoding="utf-8").replace(
                "ctx_partial_failure durable content",
                "ctx_partial_failure durable content links [[B Valid After Failure]]",
            ),
            encoding="utf-8",
        )
        _write_context(valid_path, "ctx_valid_after_failure", "Valid After Failure")
        failed_payload = note_index_from_path(
            failed_path,
            "Alexandria/Contexts/Projects/A Partial Failure.md",
            alexandria_root="Alexandria",
        )
        valid_payload = note_index_from_path(
            valid_path,
            "Alexandria/Contexts/Projects/B Valid After Failure.md",
            alexandria_root="Alexandria",
        )
        assert failed_payload is not None
        assert valid_payload is not None
        assert failed_payload.chunks
        assert failed_payload.edges
        failure_injections: list[str] = []
        pre_failure_state: list[tuple[bool, int, int, int]] = []

        async def record_then_fail_once(
            session: AsyncSession,
            *,
            context_id: str,
            change_kind: str,
            content_hash: bytes,
            recorded_at: datetime,
        ) -> None:
            await record_obsidian_context_change(
                session=session,
                context_id=context_id,
                change_kind=change_kind,
                content_hash=content_hash,
                recorded_at=recorded_at,
            )
            if context_id == failed_payload.note_id and not failure_injections:
                indexed_note = await session.get(
                    ObsidianFileORM,
                    failed_payload.note_id,
                )
                indexed_chunks = await session.scalars(
                    select(ObsidianChunkORM).where(
                        ObsidianChunkORM.note_id == failed_payload.note_id
                    )
                )
                indexed_edges = await session.scalars(
                    select(ObsidianEdgeORM).where(
                        ObsidianEdgeORM.source_note_id == failed_payload.note_id
                    )
                )
                indexed_changes = await session.scalars(
                    select(ContextChangeLogORM).where(
                        ContextChangeLogORM.context_id == failed_payload.note_id
                    )
                )
                pre_failure_state.append(
                    (
                        indexed_note is not None,
                        len(indexed_chunks.all()),
                        len(indexed_edges.all()),
                        len(indexed_changes.all()),
                    )
                )
                failure_injections.append(context_id)
                raise SQLAlchemyError("failure after partial SQL writes")

        repository = create_obsidian_index_repositories(
            session=session,
            context_change_recorder=record_then_fail_once,
        )
        try:
            error = ""
            try:
                await repository.writes.upsert_note(failed_payload)
            except ObsidianIndexWriteError as exc:
                error = str(exc)

            failed_note = await session.get(ObsidianFileORM, failed_payload.note_id)
            failed_chunks = await session.scalars(
                select(ObsidianChunkORM).where(
                    ObsidianChunkORM.note_id == failed_payload.note_id
                )
            )
            failed_edges = await session.scalars(
                select(ObsidianEdgeORM).where(
                    ObsidianEdgeORM.source_note_id == failed_payload.note_id
                )
            )
            failed_changes = await session.scalars(
                select(ContextChangeLogORM).where(
                    ContextChangeLogORM.context_id == failed_payload.note_id
                )
            )
            indexed = await repository.writes.upsert_note(valid_payload)
            return (
                error,
                failed_note is None,
                len(failed_chunks.all()),
                len(failed_edges.all()),
                len(failed_changes.all()),
                len(failure_injections),
                indexed.note_id,
                pre_failure_state[0],
            )
        finally:
            await session.close()
            await database.shutdown()

    (
        error,
        failed_note_absent,
        failed_chunk_count,
        failed_edge_count,
        failed_change_count,
        failure_injection_count,
        indexed_note_id,
        pre_failure_observation,
    ) = anyio.run(scenario)

    assert "failed to index Obsidian note" in error
    assert pre_failure_observation[0] is True
    assert pre_failure_observation[1] > 0
    assert pre_failure_observation[2] > 0
    assert pre_failure_observation[3] == 1
    assert failed_note_absent is True
    assert failed_chunk_count == 0
    assert failed_edge_count == 0
    assert failed_change_count == 0
    assert failure_injection_count == 1
    assert indexed_note_id == "ctx_valid_after_failure"


def test_index_write_records_max_width_context_id() -> None:
    """Index writes and their change records support the full note-id width."""
    note_id = "x" * 255
    body = "# Maximum-width context\n\nIndexed durable content."

    async def scenario() -> str | None:
        database = Database(database_url=_database_url(), create_schema=True)
        await database.initialize()
        session = database.session()
        repository = create_obsidian_index_repositories(
            session=session,
            context_change_recorder=record_obsidian_context_change,
        )
        payload = ObsidianNoteIndex(
            note_id=note_id,
            relative_path="Alexandria/Contexts/Projects/Maximum Width.md",
            alexandria_type=AlexandriaNoteType.CONTEXT,
            title="Maximum Width",
            status="current",
            tags=(),
            project="project-a",
            source="regression-test",
            content_hash="a" * 64,
            frontmatter={"id": note_id, "alexandria_type": "context"},
            body=body,
            size_bytes=len(body.encode("utf-8")),
            modified_at=datetime.now(UTC),
            chunks=(),
        )
        try:
            await repository.writes.upsert_note(payload)
            await session.commit()
            return await session.scalar(
                select(ContextChangeLogORM.context_id).where(
                    ContextChangeLogORM.context_id == note_id
                )
            )
        finally:
            await session.close()
            await database.shutdown()

    stored_id = anyio.run(scenario)

    assert stored_id == note_id
