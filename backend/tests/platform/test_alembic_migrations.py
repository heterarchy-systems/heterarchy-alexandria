"""PostgreSQL Alembic head and schema contracts."""

from __future__ import annotations

import os
from uuid import uuid4

import anyio
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from app.shared.infrastructure.database import Database
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine


def _expected_head() -> str:
    config = Config("alembic.ini")
    config.set_main_option("script_location", "migrations")
    head = ScriptDirectory.from_config(config).get_current_head()
    assert head is not None
    return head


def test_alembic_database_is_at_single_postgresql_head() -> None:
    """The migrated test database should match the repository's single Alembic head."""

    async def scenario() -> str | None:
        database = Database(database_url=os.environ["DATABASE_URL"])
        try:
            async with database.session_factory()() as session:
                return await session.scalar(
                    text("SELECT version_num FROM alembic_version")
                )
        finally:
            await database.shutdown()

    assert anyio.run(scenario) == _expected_head()


def test_alembic_head_has_postgresql_search_storage() -> None:
    """PostgreSQL head keeps pgvector and Obsidian search tables, not SQL Context ones."""

    async def scenario() -> tuple[bool, tuple[str, ...]]:
        database = Database(database_url=os.environ["DATABASE_URL"])
        try:
            async with database.session_factory()() as session:
                vector_present = bool(
                    await session.scalar(
                        text(
                            "SELECT EXISTS (SELECT 1 FROM pg_extension "
                            "WHERE extname = 'vector')"
                        )
                    )
                )
                rows = await session.execute(
                    text(
                        "SELECT tablename FROM pg_tables WHERE schemaname = 'public' "
                        "AND tablename IN ('contexts', 'context_chunks', "
                        "'context_access_events', 'obsidian_files', 'obsidian_chunks')"
                    )
                )
                return vector_present, tuple(sorted(str(row[0]) for row in rows))
        finally:
            await database.shutdown()

    assert anyio.run(scenario) == (True, ("obsidian_chunks", "obsidian_files"))


def test_alembic_head_keeps_oauth_and_drops_reconciliation_tables() -> None:
    """Current head keeps durable OAuth tables and drops retired reconciliation ones."""

    async def scenario() -> tuple[tuple[str, ...], tuple[str, ...]]:
        database = Database(database_url=os.environ["DATABASE_URL"])
        try:
            async with database.session_factory()() as session:
                oauth_rows = await session.execute(
                    text(
                        "SELECT tablename FROM pg_tables WHERE schemaname = 'public' "
                        "AND tablename LIKE 'mcp_oauth_%'"
                    )
                )
                retired_rows = await session.execute(
                    text(
                        "SELECT tablename FROM pg_tables WHERE schemaname = 'public' "
                        "AND (tablename LIKE 'memory_reconciliation_%' "
                        "OR tablename IN ("
                        "'memory_reconciliation_plans', "
                        "'memory_reconciliation_results', "
                        "'memory_relations', "
                        "'memory_conflict_sets', "
                        "'context_temporal_states'))"
                    )
                )
                return (
                    tuple(sorted(str(row[0]) for row in oauth_rows)),
                    tuple(sorted(str(row[0]) for row in retired_rows)),
                )
        finally:
            await database.shutdown()

    oauth_tables, retired_tables = anyio.run(scenario)
    assert any(name.startswith("mcp_oauth_") for name in oauth_tables)
    assert retired_tables == ()


def test_alembic_head_does_not_restore_retired_library_crud_tables() -> None:
    """Retired SQLite-era library CRUD tables must remain absent at PostgreSQL head."""

    async def scenario() -> tuple[str, ...]:
        database = Database(database_url=os.environ["DATABASE_URL"])
        try:
            async with database.session_factory()() as session:
                rows = await session.execute(
                    text(
                        "SELECT tablename FROM pg_tables WHERE schemaname = 'public' "
                        "AND tablename IN ('library_items', 'prompt_library_items', "
                        "'memory_compact_artifacts')"
                    )
                )
                return tuple(str(row[0]) for row in rows)
        finally:
            await database.shutdown()

    assert anyio.run(scenario) == ()


def test_alembic_head_applies_index_changelog_and_oauth_schema_cleanup() -> None:
    """Head drops dead index columns, change-log meta, and split OAuth auth tables."""

    async def scenario() -> tuple[set[str], set[str], set[str], set[str]]:
        database = Database(database_url=os.environ["DATABASE_URL"])
        try:
            async with database.session_factory()() as session:
                tables = set(
                    (
                        await session.scalars(
                            text(
                                "SELECT tablename FROM pg_tables "
                                "WHERE schemaname = 'public'"
                            )
                        )
                    ).all()
                )
                chunk_columns = set(
                    (
                        await session.scalars(
                            text(
                                "SELECT column_name FROM information_schema.columns "
                                "WHERE table_schema = 'public' "
                                "AND table_name = 'obsidian_chunks'"
                            )
                        )
                    ).all()
                )
                edge_columns = set(
                    (
                        await session.scalars(
                            text(
                                "SELECT column_name FROM information_schema.columns "
                                "WHERE table_schema = 'public' "
                                "AND table_name = 'obsidian_edges'"
                            )
                        )
                    ).all()
                )
                edge_indexes = set(
                    (
                        await session.scalars(
                            text(
                                "SELECT indexname FROM pg_indexes "
                                "WHERE schemaname = 'public' "
                                "AND tablename = 'obsidian_edges'"
                            )
                        )
                    ).all()
                )
                return tables, chunk_columns, edge_columns, edge_indexes
        finally:
            await database.shutdown()

    tables, chunk_columns, edge_columns, edge_indexes = anyio.run(scenario)

    assert "context_change_log_meta" not in tables
    assert "mcp_oauth_authorization_requests" not in tables
    assert "mcp_oauth_authorization_codes" not in tables
    assert "mcp_oauth_authorizations" in tables
    assert "embedding_fingerprint" not in chunk_columns
    assert "embedding_fingerprint_key" in chunk_columns
    assert "created_at" not in edge_columns
    assert "source_path" not in edge_columns
    assert "indexed_at" in edge_columns
    assert "ix_obsidian_edges_source_path" not in edge_indexes


def test_alembic_schema_cleanup_migration_seeds_identity_and_preserves_active_oauth_codes() -> (
    None
):
    """Upgrading from 202612041730_drop_reconcile preserves high_water_seq and active codes."""
    base_url = os.environ["DATABASE_URL"].rsplit("/", maxsplit=1)[0]
    admin_url = f"{base_url}/postgres"
    temp_db_name = f"alexandria_mig_{uuid4().hex[:12]}"
    temp_db_url = f"{base_url}/{temp_db_name}"

    async def create_temp_db() -> None:
        engine = create_async_engine(admin_url, isolation_level="AUTOCOMMIT")
        try:
            async with engine.connect() as conn:
                await conn.execute(text(f'CREATE DATABASE "{temp_db_name}"'))
        finally:
            await engine.dispose()

    async def drop_temp_db() -> None:
        engine = create_async_engine(admin_url, isolation_level="AUTOCOMMIT")
        try:
            async with engine.connect() as conn:
                await conn.execute(
                    text(
                        "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                        "WHERE datname = :name AND pid <> pg_backend_pid()"
                    ),
                    {"name": temp_db_name},
                )
                await conn.execute(text(f'DROP DATABASE IF EXISTS "{temp_db_name}"'))
        finally:
            await engine.dispose()

    async def seed_pre_upgrade() -> None:
        engine = create_async_engine(temp_db_url)
        try:
            async with engine.begin() as conn:
                await conn.execute(
                    text(
                        "UPDATE context_change_log_meta SET high_water_seq = 42 "
                        "WHERE singleton_id = 1"
                    )
                )
                await conn.execute(
                    text(
                        "INSERT INTO mcp_oauth_clients "
                        "(client_id, client_secret_ciphertext, client_metadata, issued_at, secret_expires_at) "
                        "VALUES ('mig-client', NULL, '{}'::json, 1000, NULL)"
                    )
                )
                await conn.execute(
                    text(
                        "INSERT INTO mcp_oauth_authorization_requests "
                        "(request_id, client_id, client_name, state, scopes, code_challenge, "
                        "redirect_uri, redirect_uri_provided_explicitly, resource, expires_at, "
                        "approval_attempts, consumed_at) "
                        "VALUES ('consumed-req', 'mig-client', 'Mig', NULL, '[\"mcp\"]'::json, "
                        "'ch', 'https://cb', true, 'http://res', 2000, 0, 1500)"
                    )
                )
                await conn.execute(
                    text(
                        "INSERT INTO mcp_oauth_authorization_codes "
                        "(code_hash, client_id, scopes, code_challenge, redirect_uri, "
                        "redirect_uri_provided_explicitly, resource, expires_at, consumed_at) "
                        "VALUES ('active-hash', 'mig-client', '[\"mcp\"]'::json, 'ch', "
                        "'https://cb', true, 'http://res', 2000, NULL)"
                    )
                )
        finally:
            await engine.dispose()

    async def verify_post_upgrade() -> tuple[int, list[tuple[str, str | None]]]:
        engine = create_async_engine(temp_db_url)
        try:
            async with engine.begin() as conn:
                next_seq = await conn.scalar(
                    text(
                        "INSERT INTO context_change_log "
                        "(context_id, change_kind, content_hash, recorded_at) "
                        "VALUES ('obsidian:post-mig', 'created', decode(repeat('00', 32), 'hex'), now()) "
                        "RETURNING sequence"
                    )
                )
                auth_rows = (
                    await conn.execute(
                        text(
                            "SELECT request_id, code_hash FROM mcp_oauth_authorizations "
                            "ORDER BY request_id"
                        )
                    )
                ).all()
                return int(next_seq), [(str(r[0]), r[1]) for r in auth_rows]
        finally:
            await engine.dispose()

    previous_url = os.environ["DATABASE_URL"]
    anyio.run(create_temp_db)
    try:
        os.environ["DATABASE_URL"] = temp_db_url
        config = Config()
        config.set_main_option("script_location", "migrations")
        command.upgrade(config, "202612041730_drop_reconcile")
        anyio.run(seed_pre_upgrade)
        command.upgrade(config, "head")
        next_seq, auth_rows = anyio.run(verify_post_upgrade)
    finally:
        os.environ["DATABASE_URL"] = previous_url
        anyio.run(drop_temp_db)

    assert next_seq == 43
    assert auth_rows == [("code:active-hash", "active-hash")]
