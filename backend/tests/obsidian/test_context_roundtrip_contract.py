"""Canonical Context lifecycle and round-trip regression contracts."""

from __future__ import annotations

import os
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import anyio
from pytest import MonkeyPatch, raises
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from tests.contract_builder import build
from tests.obsidian.note_seed import save_note
from tests.obsidian.runtime_fixture import create_test_obsidian_runtime

from app.memory.application.integration.obsidian_context_read_mapper import (
    context_record_from_obsidian_note,
)
from app.memory.domain.contracts.context_recall_contracts import (
    ContextRecallFilter,
    ScopeIdentity,
)
from app.memory.domain.entities.context_read_models import ContextRecord
from app.memory.domain.event_enum.context_enums import ContextKind, ContextScope
from app.memory.infrastructure.repositories.contexts.search.obsidian_recall_policy import (
    recall_note_clause,
)
from app.obsidian.application.notes.obsidian_note_indexer import note_index_from_path
from app.obsidian.domain.contracts.obsidian_contracts import (
    ObsidianNoteIndex,
    ObsidianSaveNote,
)
from app.obsidian.domain.entities.obsidian_note import ObsidianNote
from app.obsidian.domain.event_enum.obsidian_enums import AlexandriaNoteType
from app.obsidian.infrastructure.models.obsidian_index_models import (
    ObsidianFileORM,
)
from app.obsidian.infrastructure.repositories.obsidian_index_repository import (
    create_obsidian_index_repositories,
)
from app.platform.composition.obsidian import ObsidianRuntime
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
    database = Database(database_url=_database_url())
    session = database.session()
    service = create_test_obsidian_runtime(
        repository=create_obsidian_index_repositories(session=session),
        vault_path=str(tmp_path / "vault"),
    )
    return database, session, service


def _context_save(
    note_id: str,
    title: str,
    body: str,
    frontmatter: dict[str, str],
) -> ObsidianSaveNote:
    return build(
        ObsidianSaveNote,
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


def test_lost_root_and_later_mtime_cannot_erase_an_observed_revision(
    tmp_path: Path,
) -> None:
    """Missing volumes and file touches are not edits to the witnessed content."""

    async def scenario() -> None:
        database, session, service = await _service(tmp_path)
        root = tmp_path / "vault" / "Alexandria"
        path = root / "published.md"
        _write_context(path, "published", "Published")
        path.write_text(
            path.read_text().replace(
                "status: current",
                "status: current\navailable_at: '2020-01-01T00:00:00Z'",
            )
        )
        try:
            await service.vault.reindex()
            await session.commit()
            original = await service.notes.reader.read_note("published")
            assert original.revision_seen_at is not None
            root.rename(tmp_path / "detached")
            with raises(ObsidianValidationError, match="root"):
                await service.vault.reindex()
            await session.commit()
            assert await session.get(ObsidianFileORM, "published") is not None
            (tmp_path / "detached").rename(root)
            when = original.revision_seen_at.timestamp() + 60
            os.utime(path, (when, when))
            await service.vault.reindex()
            touched = await service.notes.reader.read_note("published")
            record = context_record_from_obsidian_note(touched)
            assert touched.revision_seen_at == original.revision_seen_at
            assert record.created_at == original.revision_seen_at
            window = build(
                ContextRecallFilter,
                limit=1,
                scope_identity=build(
                    ScopeIdentity,
                    include_scopes=(ContextScope.PROJECT,),
                    project="project-a",
                ),
                created_after=record.created_at,
                created_before=record.created_at + timedelta(seconds=1),
            )
            assert (
                await session.scalar(
                    select(ObsidianFileORM.note_id).where(recall_note_clause(window))
                )
                == "published"
            )
        finally:
            await session.close()
            await database.shutdown()

    anyio.run(scenario)


def test_three_node_supersede_chain_survives_reindex_with_bidirectional_links(
    tmp_path: Path,
) -> None:
    """A<-B<-C must retain both links on B and correct lifecycle states."""

    async def scenario() -> tuple[ObsidianNote, ObsidianNote, ObsidianNote, list[str]]:
        database, session, service = await _service(tmp_path)
        try:
            await save_note(
                service.notes,
                _context_save("ctx_a", "Context A", "# A\n\nfirst revision", {}),
            )
            await save_note(
                service.notes,
                _context_save(
                    "ctx_b",
                    "Context B",
                    "# B\n\nsecond revision",
                    {"supersedes_context_id": "ctx_a"},
                ),
            )
            await save_note(
                service.notes,
                _context_save(
                    "ctx_c",
                    "Context C",
                    "# C\n\nthird revision",
                    {"supersedes_context_id": "ctx_b"},
                ),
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


def test_supersession_cannot_displace_another_projects_current_note(
    tmp_path: Path,
) -> None:
    async def scenario() -> None:
        database, session, service = await _service(tmp_path)
        try:
            await save_note(
                service.notes, _context_save("owned", "Original", "first", {})
            )
            foreign = replace(
                _context_save(
                    "other", "Correction", "second", {"supersedes_context_id": "owned"}
                ),
                project="project-b",
            )
            with raises(ObsidianValidationError, match="INVALID_SUPERSEDE"):
                await save_note(service.notes, foreign)
            path = tmp_path / "vault/Alexandria/Contexts/Projects/Out of scope.md"
            _write_context(path, "copied", "Out of scope")
            path.write_text(
                path.read_text(encoding="utf-8").replace(
                    "project: project-a",
                    "project: project-b\nsupersedes_context_id: owned",
                ),
                encoding="utf-8",
            )
            rebuilt = await service.vault.reindex()
            assert [(e.context_id, e.error_code) for e in rebuilt.error_details] == [
                ("copied", "INVALID_SUPERSEDE")
            ]
            assert (await service.notes.reader.read_note("owned")).status == "current"
        finally:
            await session.close()
            await database.shutdown()

    anyio.run(scenario)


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


def test_supersede_preserves_nested_unknown_yaml_bytes(tmp_path: Path) -> None:
    """Writing a replacement must preserve unknown YAML on the old Context."""

    async def scenario() -> bytes:
        database, session, service = await _service(tmp_path)
        try:
            original = await save_note(
                service.notes,
                _context_save(
                    "ctx_supersede_metadata",
                    "Supersede Metadata",
                    "# Original\n\nunknown metadata contract",
                    {},
                ),
            )
            original_path = tmp_path / "vault" / original.relative_path
            _inject_nested_metadata(original_path)
            edited = original_path.read_bytes()
            with raises(ObsidianValidationError, match="changed"):
                await service.context_lifecycle.mark_superseded(
                    original.note_id,
                    "ctx_supersede_metadata_replacement",
                )
            assert original_path.read_bytes() == edited
            await service.vault.reindex()
            await save_note(
                service.notes,
                _context_save(
                    "ctx_supersede_metadata_replacement",
                    "Supersede Metadata Replacement",
                    "# Replacement\n\nnew canonical revision",
                    {"supersedes_context_id": original.note_id},
                ),
            )
            return original_path.read_bytes()
        finally:
            await session.close()
            await database.shutdown()

    superseded_document = anyio.run(scenario)

    assert NESTED_METADATA in superseded_document


def test_context_kind_and_aware_timestamps_survive_save_reindex_read(
    tmp_path: Path,
) -> None:
    """Canonical kind and aware timestamps must survive the full round trip."""

    async def scenario() -> tuple[ContextRecord, list[str]]:
        database, session, service = await _service(tmp_path)
        try:
            saved = await save_note(
                service.notes,
                _context_save(
                    "ctx_handoff_roundtrip",
                    "Handoff Roundtrip",
                    "# Handoff\n\nrestore exact canonical metadata",
                    {
                        "context_kind": "HANDOFF",
                    },
                ),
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
                await save_note(
                    service.notes,
                    build(
                        ObsidianSaveNote,
                        title="Missing Scope",
                        body="# Missing Scope\n\ninvalid inferred identity",
                        alexandria_type=AlexandriaNoteType.CONTEXT,
                        note_id="ctx_missing_explicit_scope",
                        status="current",
                        project="project-a",
                    ),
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
        database = Database(database_url=_database_url())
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


def test_index_write_records_max_width_context_id() -> None:
    """Index writes support the full 255-char note-id width."""
    note_id = "x" * 255
    body = "# Maximum-width context\n\nIndexed durable content."

    async def scenario() -> str | None:
        database = Database(database_url=_database_url())
        session = database.session()
        repository = create_obsidian_index_repositories(session=session)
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
            source_hash=None,
        )
        try:
            await repository.writes.upsert_note(payload)
            await session.commit()
            return await session.scalar(
                select(ObsidianFileORM.note_id).where(
                    ObsidianFileORM.note_id == note_id
                )
            )
        finally:
            await session.close()
            await database.shutdown()

    stored_id = anyio.run(scenario)

    assert stored_id == note_id
