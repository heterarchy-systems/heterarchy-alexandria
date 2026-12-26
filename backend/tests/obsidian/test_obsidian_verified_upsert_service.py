"""Real PostgreSQL/Markdown regression tests for verified logical upsert."""

from __future__ import annotations

import asyncio
import os
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import anyio
import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from tests.obsidian.runtime_fixture import create_test_obsidian_runtime

from app.memory.domain.event_enum.context_enums import ContextKind, MemoryFunction
from app.memory.domain.types.context_payload_types import ContextProvenancePayload
from app.obsidian.application.notes.verified_upsert.obsidian_verified_upsert_service import (
    ObsidianVerifiedUpsertService,
)
from app.obsidian.application.service.notes.obsidian_canonical_identity_service import (
    ObsidianCanonicalIdentityService,
)
from app.obsidian.domain.contracts.obsidian_logical_identity import (
    ObsidianLogicalIdentity,
)
from app.obsidian.domain.contracts.obsidian_verified_upsert import (
    LogicalIdentitySelector,
    ObsidianVerifiedProjectionStatus,
    ObsidianVerifiedUpsertOperation,
    ObsidianVerifiedUpsertRequest,
)
from app.obsidian.domain.entities.obsidian_note import (
    ObsidianNote,
    ObsidianNoteWriteResult,
)
from app.obsidian.domain.event_enum.obsidian_enums import AlexandriaNoteType
from app.obsidian.domain.verified_upsert_exceptions import (
    ObsidianVerifiedUpsertRecoveryRequiredError,
)
from app.obsidian.infrastructure.markdown import atomic_markdown_write
from app.obsidian.infrastructure.obsidian_vault_config_store import (
    ObsidianVaultConfigStore,
)
from app.obsidian.infrastructure.repositories.obsidian_index_repository import (
    create_obsidian_index_repositories,
)
from app.platform.composition.obsidian import ObsidianRuntime
from app.shared.application.index_maintenance_coordinator import (
    IndexMaintenanceCoordinator,
)
from app.shared.exceptions.obsidian_exceptions import (
    ObsidianIdempotencyConflictError,
    ObsidianIdentityConflictError,
    ObsidianWriteConflictError,
)
from app.shared.infrastructure.database import Database
from app.shared.infrastructure.postgres_advisory_lock import PostgresAdvisoryLock


def _request(
    *,
    key: str,
    body: str,
    expected: str | None = None,
) -> ObsidianVerifiedUpsertRequest:
    """Build one real managed-note request."""
    return ObsidianVerifiedUpsertRequest(
        identity=ObsidianLogicalIdentity(
            project="Project",
            report="Morning Read",
            date="2026-09-08",
            entity="ETH",
        ),
        title="ETH Morning Read",
        body=body,
        alexandria_type=AlexandriaNoteType.JOB_PLAN,
        idempotency_key=key,
        expected_content_hash=expected,
    )


def _real_service(
    database: Database,
    session: AsyncSession,
    vault_path: Path,
    commit_projection: Callable[[], Awaitable[None]] | None = None,
) -> tuple[ObsidianVerifiedUpsertService, ObsidianRuntime]:
    """Assemble the real PostgreSQL/Markdown authority for one session."""
    repository = create_obsidian_index_repositories(session=session)
    store = ObsidianVaultConfigStore(
        default_vault_path=str(vault_path),
        default_alexandria_root="Alexandria",
        config_path=None,
    )
    coordinator = IndexMaintenanceCoordinator(
        process_lock=PostgresAdvisoryLock(
            database.engine,
            namespace="heterarchy-alexandria:test-verified-upsert",
        )
    )
    obsidian = create_test_obsidian_runtime(
        repository=repository,
        vault_config_store=store,
        index_maintenance_coordinator=coordinator,
    )
    service = ObsidianVerifiedUpsertService(
        note_service=obsidian.notes,
        canonical_identity_service=ObsidianCanonicalIdentityService(
            reader=obsidian.notes.reader,
            inventory=obsidian.inventory,
            vault_config_store=store,
        ),
        vault_config_store=store,
        index_maintenance_coordinator=coordinator,
        commit_projection=(
            session.commit if commit_projection is None else commit_projection
        ),
        rollback_projection=session.rollback,
    )
    return service, obsidian


async def _failing_commit() -> None:
    """Inject a projection transaction failure at the owned commit boundary."""
    raise RuntimeError("projection commit failed")


def test_verified_upsert_real_markdown_postgres_replay_and_cas(
    tmp_path: Path,
) -> None:
    """The high-level write uses real source/index persistence and CAS evidence."""

    async def scenario() -> None:
        database = Database(
            database_url=os.environ["DATABASE_URL"],
        )
        session = database.session()
        vault_path = tmp_path / "real-vault"
        (vault_path / "Alexandria").mkdir(parents=True)
        try:
            service, obsidian = _real_service(database, session, vault_path)
            first = await service.upsert(_request(key="real-1", body="fact"))
            replay = await service.upsert(_request(key="real-1", body="fact"))
            with pytest.raises(ObsidianWriteConflictError):
                await service.upsert(_request(key="real-2", body="changed"))
            updated = await service.upsert(
                _request(
                    key="real-3",
                    body="changed",
                    expected=first.content_hash,
                )
            )
            source = await obsidian.inventory.source_snapshot(100)
        finally:
            await session.close()
            await database.shutdown()

        assert first.operation is ObsidianVerifiedUpsertOperation.CREATED
        assert replay.operation is ObsidianVerifiedUpsertOperation.IDEMPOTENT_REPLAY
        assert updated.operation is ObsidianVerifiedUpsertOperation.UPDATED
        assert source.complete is True
        assert len(source.notes) == 1

    anyio.run(scenario)


def test_verified_upsert_dated_context_preserves_edition(tmp_path: Path) -> None:
    """Dated Context replay is stable and CAS cannot replace its edition."""

    async def scenario() -> None:
        database = Database(database_url=os.environ["DATABASE_URL"])
        session = database.session()
        vault_path = tmp_path / "dated-context-vault"
        (vault_path / "Alexandria").mkdir(parents=True)
        try:
            service, obsidian = _real_service(database, session, vault_path)
            dated = replace(
                _request(key="dated-create", body="fact"),
                alexandria_type=AlexandriaNoteType.CONTEXT,
                available_at=datetime(2026, 9, 8, 12, tzinfo=UTC),
                context_kind=ContextKind.BUG_ROOT_CAUSE,
                memory_function=MemoryFunction.EXPERIENTIAL,
            )
            created = await service.upsert(dated)
            replay = await service.upsert(
                replace(dated, idempotency_key="dated-replay")
            )
            with pytest.raises(ObsidianIdempotencyConflictError):
                await service.upsert(
                    replace(dated, memory_function=MemoryFunction.PROCEDURAL)
                )
            with pytest.raises(ObsidianWriteConflictError, match="distinct identity"):
                await service.upsert(
                    replace(
                        dated,
                        idempotency_key="dated-cas-edit",
                        body="changed",
                        expected_content_hash=created.content_hash,
                    )
                )
            # A separate edition can legitimately have byte-identical content.
            repeat = await service.upsert(
                replace(
                    dated,
                    identity=replace(dated.identity, edition="final"),
                    idempotency_key="dated-final",
                )
            )
            assert repeat.note_id != created.note_id
            rebuilt = await obsidian.vault.reindex()
            assert rebuilt.files_seen == 2 and not rebuilt.error_details
            assert (
                await obsidian.notes.reader.read_note(note_id=repeat.note_id)
            ).frontmatter["edition"] == "final"
            note = await obsidian.notes.reader.read_note(note_id=created.note_id)
        finally:
            await session.close()
            await database.shutdown()

        assert created.operation is ObsidianVerifiedUpsertOperation.CREATED
        assert replay.operation is ObsidianVerifiedUpsertOperation.IDEMPOTENT_REPLAY
        assert note.body.strip() == "fact"
        assert note.frontmatter["available_at"] == "2026-09-08T12:00:00+00:00"
        assert note.frontmatter["memory_function"] == "EXPERIENTIAL"
        assert note.frontmatter["context_kind"] == "BUG_ROOT_CAUSE"

    anyio.run(scenario)


def test_verified_upsert_rejects_private_project_identity_source(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Project upserts refuse private owners and restricted visibility safely."""

    async def scenario() -> None:
        database = Database(database_url=os.environ["DATABASE_URL"])
        session = database.session()
        vault_path = tmp_path / "private-context-vault"
        (vault_path / "Alexandria").mkdir(parents=True)
        try:
            service, obsidian = _real_service(database, session, vault_path)
            created = await service.upsert(
                _request(key="private-seed", body="private-source-body")
            )
            note = await obsidian.notes.reader.read_note(note_id=created.note_id)
            private_values = (
                ("workspace_id", "other-workspace"),
                ("visibility", "USER"),
                ("visibility", False),
            )
            for field_name, field_value in private_values:
                private_note = replace(
                    note,
                    frontmatter={**note.frontmatter, field_name: field_value},
                )

                async def read_private_note(
                    _resolution: object,
                    note: ObsidianNote = private_note,
                ) -> ObsidianNote:
                    return note

                monkeypatch.setattr(
                    service._readback,
                    "read_existing_for_resolution",
                    read_private_note,
                )
                with pytest.raises(ObsidianIdentityConflictError) as conflict:
                    await service.upsert(
                        _request(
                            key=f"private-{field_name}-{field_value}",
                            body="private-source-body",
                        )
                    )
                assert "private-source-body" not in str(conflict.value)
        finally:
            await session.close()
            await database.shutdown()

    anyio.run(scenario)


def test_verified_upsert_over_a_context_conflicts_on_first_call_and_retry(
    tmp_path: Path,
) -> None:
    """A type conflict leaves no checkpoint that would turn the retry into recovery."""

    async def scenario() -> None:
        database = Database(
            database_url=os.environ["DATABASE_URL"],
        )
        session = database.session()
        vault_path = tmp_path / "context-vault"
        (vault_path / "Alexandria").mkdir(parents=True)
        try:
            service, obsidian = _real_service(database, session, vault_path)
            context = await service.upsert(
                replace(
                    _request(key="context", body="fact"),
                    alexandria_type=AlexandriaNoteType.CONTEXT,
                )
            )
            retype = _request(
                key="retype", body="changed", expected=context.content_hash
            )
            for _ in range(2):
                with pytest.raises(ObsidianIdentityConflictError):
                    await service.upsert(retype)
            retained = await obsidian.notes.reader.read_note(context.note_id)
        finally:
            await session.close()
            await database.shutdown()

        assert retained.alexandria_type is AlexandriaNoteType.CONTEXT
        assert retained.content_hash == context.content_hash

    anyio.run(scenario)


def test_verified_upsert_real_postgres_lock_serializes_distinct_retries(
    tmp_path: Path,
) -> None:
    """Two independent sessions converge on one active logical Markdown note."""

    async def scenario() -> None:
        database = Database(
            database_url=os.environ["DATABASE_URL"],
        )
        session_a = database.session()
        session_b = database.session()
        vault_path = tmp_path / "concurrent-vault"
        (vault_path / "Alexandria").mkdir(parents=True)
        try:
            service_a, obsidian_a = _real_service(database, session_a, vault_path)
            service_b, _ = _real_service(database, session_b, vault_path)
            first, second = await asyncio.gather(
                service_a.upsert(_request(key="concurrent-a", body="fact")),
                service_b.upsert(_request(key="concurrent-b", body="fact")),
            )
            source = await obsidian_a.inventory.source_snapshot(100)
        finally:
            await session_a.close()
            await session_b.close()
            await database.shutdown()

        assert {first.operation, second.operation} == {
            ObsidianVerifiedUpsertOperation.CREATED,
            ObsidianVerifiedUpsertOperation.IDEMPOTENT_REPLAY,
        }
        assert source.complete is True
        assert len(source.notes) == 1

    anyio.run(scenario)


def test_verified_upsert_unknown_outcome_source_deletion_blocks_retry(
    tmp_path: Path,
) -> None:
    """An admitted unknown create never falls through to a fresh mutation."""

    async def scenario() -> None:
        database = Database(
            database_url=os.environ["DATABASE_URL"],
        )
        session = database.session()
        vault_path = tmp_path / "recovery-vault"
        (vault_path / "Alexandria").mkdir(parents=True)
        try:
            failing, _ = _real_service(
                database,
                session,
                vault_path,
                commit_projection=_failing_commit,
            )
            degraded = await failing.upsert(_request(key="unknown-create", body="fact"))
            source_path = vault_path / degraded.canonical_path
            assert source_path.exists()
            source_path.unlink()

            recovered, _ = _real_service(database, session, vault_path)
            with pytest.raises(ObsidianVerifiedUpsertRecoveryRequiredError):
                await recovered.upsert(_request(key="unknown-create", body="fact"))
            assert not source_path.exists()
        finally:
            await session.close()
            await database.shutdown()

    anyio.run(scenario)


def test_verified_upsert_fsync_failure_keeps_source_outcome_unknown(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A post-replace directory fsync failure cannot become verified storage."""

    sync_calls = 0

    def fail_directory_sync(path: Path) -> None:
        nonlocal sync_calls
        sync_calls += 1
        if path.name in {"ETH", "09"}:
            raise OSError(f"directory fsync failed after atomic replace: {path}")

    monkeypatch.setattr(atomic_markdown_write, "sync_directory", fail_directory_sync)

    async def scenario() -> tuple[
        ObsidianVerifiedProjectionStatus, bool, tuple[str, ...], bool
    ]:
        database = Database(
            database_url=os.environ["DATABASE_URL"],
        )
        session = database.session()
        vault_path = tmp_path / "fsync-vault"
        (vault_path / "Alexandria").mkdir(parents=True)
        try:
            service, _ = _real_service(database, session, vault_path)
            result = await service.upsert(_request(key="fsync-unknown", body="fact"))
            source_path = vault_path / result.canonical_path
            source_exists = source_path.exists()
            recovered, _ = _real_service(database, session, vault_path)
            try:
                await recovered.upsert(_request(key="fsync-unknown", body="fact"))
            except ObsidianVerifiedUpsertRecoveryRequiredError:
                replay_blocked = True
            else:
                replay_blocked = False
        finally:
            await session.close()
            await database.shutdown()
        return (
            result.storage_status,
            result.readback_verified,
            result.warnings,
            (source_exists and replay_blocked),
        )

    storage_status, readback_verified, warnings, durable_replay_blocked = anyio.run(
        scenario
    )

    assert storage_status is ObsidianVerifiedProjectionStatus.UNKNOWN
    assert readback_verified is True
    assert "SOURCE_WRITE_OUTCOME_UNKNOWN" in warnings
    assert durable_replay_blocked is True


def test_verified_upsert_verify_reads_real_source_without_mutation_lease(
    tmp_path: Path,
) -> None:
    """Verify returns source/index evidence through the observational path."""

    async def scenario() -> None:
        database = Database(
            database_url=os.environ["DATABASE_URL"],
        )
        session = database.session()
        vault_path = tmp_path / "verify-vault"
        (vault_path / "Alexandria").mkdir(parents=True)
        try:
            service, _ = _real_service(database, session, vault_path)
            await service.upsert(_request(key="verify-1", body="fact"))
            result = await service.verify(
                LogicalIdentitySelector(
                    identity=ObsidianLogicalIdentity(
                        project="Project",
                        report="Morning Read",
                        date="2026-09-08",
                        entity="ETH",
                    )
                )
            )
        finally:
            await session.close()
            await database.shutdown()

        assert result.source_readable is True
        assert result.indexed is True
        assert result.duplicate_safe is True

    anyio.run(scenario)


def test_verified_upsert_readback_accepts_redacted_body_but_rejects_real_drift(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The writer's own secret redaction is not drift; a real source change still is."""
    long_path = (
        "/Users/someone/Documents/workspace/.codex/organization-native-20261209/x"
    )
    body = f"see {long_path} for details"

    async def scenario() -> tuple[str, str]:
        database = Database(
            database_url=os.environ["DATABASE_URL"],
        )
        session = database.session()
        vault_path = tmp_path / "redaction-vault"
        (vault_path / "Alexandria").mkdir(parents=True)
        try:
            service, _ = _real_service(database, session, vault_path)
            created = await service.upsert(_request(key="redacted-1", body=body))
            stored = (vault_path / created.canonical_path).read_text(encoding="utf-8")
            assert created.readback_verified is True

            with_refs = _request(key="redacted-refs", body="fact")
            refs = await service.upsert(
                replace(
                    with_refs,
                    identity=replace(with_refs.identity, entity="SOL"),
                    provenance=ContextProvenancePayload(
                        source_actor_id=None,
                        source_actor_type=None,
                        source_run_id=None,
                        external_run_id=None,
                        artifact_refs=[long_path],
                        evidence_refs=[],
                        confidence=None,
                    ),
                )
            )
            assert refs.readback_verified is True

            original = service._readback.verified_post_commit_readback

            async def tamper_then_read(
                write_result: ObsidianNoteWriteResult,
            ) -> ObsidianNote | None:
                source = vault_path / write_result.note.relative_path
                source.write_text(
                    source.read_text(encoding="utf-8").replace("details", "TAMPERED"),
                    encoding="utf-8",
                )
                return await original(write_result)

            monkeypatch.setattr(
                service._readback, "verified_post_commit_readback", tamper_then_read
            )
            other = _request(key="redacted-2", body=body).identity
            with pytest.raises(ObsidianWriteConflictError):
                await service.upsert(
                    replace(
                        _request(key="redacted-2", body=body),
                        identity=replace(other, entity="BTC"),
                    )
                )
            return created.operation.value, stored
        finally:
            await session.close()
            await database.shutdown()

    operation, stored = anyio.run(scenario)

    assert operation == ObsidianVerifiedUpsertOperation.CREATED.value
    assert "<REDACTED_LONG_VALUE>" in stored
    assert long_path not in stored
