"""Behavior tests for the bounded Context change-log delta read path."""

from __future__ import annotations

import os
from base64 import urlsafe_b64encode
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from json import dumps

import anyio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.memory.domain.entities.context_change_log import ContextDeltaPage
from app.memory.domain.event_enum.context_enums import ContextChangeKind
from app.memory.domain.types.context_change_cursor import (
    CONTEXT_CHANGE_CURSOR_VERSION,
    CONTEXT_CHANGE_LOG_SCOPE,
    decode_context_change_cursor,
)
from app.memory.infrastructure.repositories.contexts.change_log.context_change_log_writer import (
    context_change_content_hash,
    record_context_change,
)
from app.memory.infrastructure.repositories.contexts.records.context_record_query_store import (
    ContextRecordQueryStore,
)
from app.shared.exceptions.memory_context_exceptions import (
    ContextChangeCursorInvalidError,
    ContextChangeCursorResyncRequiredError,
)
from app.shared.infrastructure.database import Database


@asynccontextmanager
async def _postgres_session() -> AsyncIterator[AsyncSession]:
    """Yield one PostgreSQL session against the migration-faithful test database."""
    database = Database(database_url=os.environ["DATABASE_URL"], create_schema=True)
    await database.initialize()
    try:
        async with database.session() as session:
            yield session
    finally:
        await database.shutdown()


async def _repository(session: AsyncSession) -> ContextRecordQueryStore:
    """Create one delta reader for the session.

    Args:
        session: Active async database session.

    Returns:
        SQL-backed change-log reader.
    """
    return ContextRecordQueryStore(session=session)


async def _record_change(
    session: AsyncSession,
    context_id: str,
    change_kind: ContextChangeKind,
    content: str,
    recorded_at: datetime | None = None,
) -> None:
    """Append one change-log entry the way the canonical index write does.

    Args:
        session: Active async database session.
        context_id: Canonical Context identifier.
        change_kind: Recorded change kind.
        content: Post-change content text.
        recorded_at: Optional shared mutation timestamp.
    """
    await record_context_change(
        session,
        context_id=context_id,
        change_kind=change_kind,
        content_hash=context_change_content_hash(content),
        recorded_at=datetime.now(UTC) if recorded_at is None else recorded_at,
    )


async def _full_delta_page(session: AsyncSession) -> ContextDeltaPage:
    """Read one fresh bounded delta page across the whole log.

    Args:
        session: Active async database session.

    Returns:
        Delta page for the whole log.
    """
    repository = await _repository(session)
    return await repository.context_delta(cursor_token=None, max_rows=64)


def _foreign_scope_token(
    scope: str, version: int = CONTEXT_CHANGE_CURSOR_VERSION
) -> str:
    """Encode a structurally valid cursor token with a foreign scope/version.

    Args:
        scope: Foreign scope string to embed.
        version: Foreign format version to embed.

    Returns:
        Encoded opaque token in the standard wire format.
    """
    payload = dumps({"v": version, "scope": scope, "last_sequence": 0})
    return urlsafe_b64encode(payload.encode("utf-8")).decode("ascii")


def test_context_change_log_migration_owns_tables_and_checked_kinds() -> None:
    """Alembic migrations should own context_change_log with PG IDENTITY and no meta table."""

    async def scenario() -> tuple[set[str], set[str], list[str], tuple[str, str]]:
        engine = create_async_engine(os.environ["DATABASE_URL"])
        try:
            async with engine.connect() as connection:
                tables = (
                    (
                        await connection.execute(
                            text(
                                "SELECT tablename FROM pg_tables WHERE schemaname = "
                                "'public' AND tablename IN "
                                "('context_change_log', 'context_change_log_meta')"
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                columns = (
                    (
                        await connection.execute(
                            text(
                                "SELECT table_name || '.' || column_name FROM "
                                "information_schema.columns WHERE table_schema = "
                                "'public' AND table_name IN ('context_change_log', "
                                "'context_change_log_meta')"
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                constraints = (
                    (
                        await connection.execute(
                            text(
                                "SELECT conname FROM pg_constraint WHERE conname IN "
                                "('ck_context_change_log_change_kind', "
                                "'ck_context_change_log_meta_singleton', "
                                "'ck_context_change_log_meta_non_negative')"
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                identity_row = (
                    await connection.execute(
                        text(
                            "SELECT is_identity, identity_generation "
                            "FROM information_schema.columns "
                            "WHERE table_schema = 'public' "
                            "AND table_name = 'context_change_log' "
                            "AND column_name = 'sequence'"
                        )
                    )
                ).one()
                return (
                    set(tables),
                    set(columns),
                    list(constraints),
                    (str(identity_row[0]), str(identity_row[1])),
                )
        finally:
            await engine.dispose()

    tables, columns, constraints, identity_spec = anyio.run(scenario)

    assert tables == {"context_change_log"}
    assert {
        "context_change_log.sequence",
        "context_change_log.context_id",
        "context_change_log.change_kind",
        "context_change_log.content_hash",
        "context_change_log.recorded_at",
    } <= columns
    assert not any(col.startswith("context_change_log_meta.") for col in columns)
    assert set(constraints) == {"ck_context_change_log_change_kind"}
    assert identity_spec == ("YES", "BY DEFAULT")


def test_context_change_log_identity_sequence_stays_monotonic_across_deletes() -> None:
    """Deleting change-log rows must never reuse or regress allocated sequences."""

    async def scenario() -> tuple[int, int]:
        async with _postgres_session() as session:
            await _record_change(
                session, "obsidian:seq-first", ContextChangeKind.CREATED, "# First"
            )
            await _record_change(
                session, "obsidian:seq-second", ContextChangeKind.UPDATED, "# Second"
            )
            await session.commit()
            before_delete = await _full_delta_page(session)
            highest_before = before_delete.entries[-1].sequence

            await session.execute(text("DELETE FROM context_change_log"))
            await session.commit()

            await _record_change(
                session, "obsidian:seq-third", ContextChangeKind.ARCHIVED, "# Third"
            )
            await session.commit()
            after_delete = await _full_delta_page(session)
            await session.commit()
            return highest_before, after_delete.entries[0].sequence

    highest_before, sequence_after_delete = anyio.run(scenario)

    assert highest_before == 2
    assert sequence_after_delete == 3


def test_context_delta_empty_log_returns_fresh_cursor_without_entries() -> None:
    """An empty log should return no entries and a usable fresh cursor."""

    async def scenario() -> tuple[bool, bool, int, bool]:
        async with _postgres_session() as session:
            repository = await _repository(session)
            first = await repository.context_delta(cursor_token=None, max_rows=32)
            second = await repository.context_delta(
                cursor_token=first.next_cursor, max_rows=32
            )
            await session.commit()
            return (
                bool(first.entries),
                first.has_more,
                decode_context_change_cursor(first.next_cursor).last_sequence,
                bool(second.entries),
            )

    has_entries, has_more, last_sequence, replay_has_entries = anyio.run(scenario)

    assert (has_entries, has_more, last_sequence, replay_has_entries) == (
        False,
        False,
        0,
        False,
    )


def test_context_delta_records_archived_transition_with_content_hash() -> None:
    """A recorded archive should surface one sequence-ordered entry with its hash."""

    async def scenario() -> tuple[str, int, str, str]:
        async with _postgres_session() as session:
            content = "# Delta archive\n\nBody that gets hashed."
            await _record_change(
                session, "obsidian:delta-archive", ContextChangeKind.ARCHIVED, content
            )
            await session.commit()

            page = await _full_delta_page(session)
            entry = page.entries[0]
            await session.commit()
            return (
                entry.change_kind,
                entry.sequence,
                entry.content_hash.hex(),
                context_change_content_hash(content).hex(),
            )

    change_kind, sequence, stored_hash, expected_hash = anyio.run(scenario)

    assert change_kind == "archived"
    assert sequence == 1
    assert stored_hash == expected_hash


def test_context_delta_orders_by_sequence_for_identical_timestamps() -> None:
    """Identical recorded_at values must not reorder sequence-ordered entries."""

    async def scenario() -> tuple[int, int, str, str]:
        async with _postgres_session() as session:
            identical_stamp = datetime(2026, 9, 14, 12, 0, tzinfo=UTC)
            await _record_change(
                session,
                "obsidian:first",
                ContextChangeKind.ARCHIVED,
                "# First",
                identical_stamp,
            )
            await _record_change(
                session,
                "obsidian:second",
                ContextChangeKind.UPDATED,
                "# Second",
                identical_stamp,
            )
            await session.commit()

            page = await _full_delta_page(session)
            entry_a, entry_b = page.entries
            await session.commit()
            return (
                entry_a.sequence,
                entry_b.sequence,
                entry_a.context_id,
                entry_b.context_id,
            )

    first_sequence, second_sequence, first_context, second_context = anyio.run(scenario)

    assert first_sequence < second_sequence
    assert first_context != second_context


def test_context_delta_pagination_resumes_exactly_without_loss_or_duplicates() -> None:
    """Paging with max_rows must deliver every entry exactly once, in order."""

    async def scenario() -> tuple[list[int], bool]:
        async with _postgres_session() as session:
            repository = await _repository(session)
            for index in range(5):
                await _record_change(
                    session,
                    f"obsidian:paged-{index}",
                    ContextChangeKind.UPDATED,
                    f"# Page {index}",
                )
                await session.commit()

            sequences: list[int] = []
            cursor: str | None = None
            while True:
                page = await repository.context_delta(cursor_token=cursor, max_rows=2)
                sequences.extend(entry.sequence for entry in page.entries)
                if not page.has_more:
                    return sequences, False
                cursor = page.next_cursor

    sequences, tail_has_more = anyio.run(scenario)

    assert len(sequences) == 5
    assert sequences == sorted(set(sequences))
    assert tail_has_more is False


def test_context_delta_rejects_corrupt_foreign_and_stale_cursors() -> None:
    """Typed errors must reject corrupt tokens and foreign scope/version tokens."""

    async def scenario() -> tuple[str, str, str]:
        async with _postgres_session() as session:
            repository = await _repository(session)
            outcomes: list[str] = []
            for token in (
                "not-a-valid-cursor-token!!!",
                _foreign_scope_token("other-consumer-scope"),
                _foreign_scope_token(CONTEXT_CHANGE_LOG_SCOPE, version=99),
            ):
                try:
                    await repository.context_delta(cursor_token=token, max_rows=32)
                    outcomes.append("accepted")
                except ContextChangeCursorInvalidError:
                    outcomes.append("invalid")
                except ContextChangeCursorResyncRequiredError:
                    outcomes.append("resync")
            await session.commit()
            return (outcomes[0], outcomes[1], outcomes[2])

    corrupt, foreign_scope, stale_version = anyio.run(scenario)

    assert corrupt == "invalid"
    assert foreign_scope == "resync"
    assert stale_version == "resync"


def test_context_delta_replay_is_idempotent_and_never_writes() -> None:
    """Re-reading one cursor must return identical entries and write nothing."""

    async def scenario() -> tuple[list[int], list[int], int]:
        async with _postgres_session() as session:
            repository = await _repository(session)
            await _record_change(
                session, "obsidian:replay", ContextChangeKind.ARCHIVED, "# Replay"
            )
            await session.commit()

            first = await repository.context_delta(cursor_token=None, max_rows=32)
            rows_after_first = await session.scalar(
                text("SELECT count(*) FROM context_change_log")
            )
            second = await repository.context_delta(cursor_token=None, max_rows=32)
            rows_after_second = await session.scalar(
                text("SELECT count(*) FROM context_change_log")
            )
            await session.commit()
            return (
                [entry.sequence for entry in first.entries],
                [entry.sequence for entry in second.entries],
                int(rows_after_second or 0) - int(rows_after_first or 0),
            )

    first_sequences, second_sequences, row_delta = anyio.run(scenario)

    assert first_sequences == second_sequences
    assert row_delta == 0


def test_rolled_back_change_record_leaves_change_log_empty() -> None:
    """A rolled-back mutation must roll its change record and sequence back too."""

    async def scenario() -> tuple[int, int]:
        async with _postgres_session() as session:
            await _record_change(
                session, "obsidian:rollback", ContextChangeKind.ARCHIVED, "# Rollback"
            )
            await session.rollback()

            empty = await _full_delta_page(session)
            await _record_change(
                session, "obsidian:rollback", ContextChangeKind.ARCHIVED, "# Rollback"
            )
            await session.commit()
            committed = await _full_delta_page(session)
            await session.commit()
            return len(empty.entries), len(committed.entries)

    empty_count, committed_count = anyio.run(scenario)

    assert empty_count == 0
    assert committed_count == 1


def test_context_delta_rejects_max_rows_outside_bounded_contract() -> None:
    """max_rows beyond the 64-row cap must fail validation, not truncate silently."""

    async def scenario() -> str:
        async with _postgres_session() as session:
            repository = await _repository(session)
            try:
                await repository.context_delta(cursor_token=None, max_rows=65)
            except Exception as exc:
                await session.commit()
                return type(exc).__name__
            await session.commit()
            return "accepted"

    outcome = anyio.run(scenario)

    assert outcome == "MemoryContextValidationError"


def test_context_change_content_hash_is_deterministic_32_bytes() -> None:
    """Content hashing must be deterministic and produce 32-byte digests."""
    first = context_change_content_hash("# Same content")
    second = context_change_content_hash("# Same content")
    other = context_change_content_hash("# Other content")

    assert first == second
    assert first != other
    assert len(first) == 32
