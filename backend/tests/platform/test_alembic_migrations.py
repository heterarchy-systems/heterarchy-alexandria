"""PostgreSQL Alembic head and schema contracts."""

from __future__ import annotations

import os
from uuid import uuid4

import anyio
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.shared.infrastructure.database import Database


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

    assert "context_change_log" not in tables
    assert "context_change_log_meta" not in tables
    assert "context_projection_integrity_snapshot" not in tables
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

    async def table_exists(table_name: str) -> bool:
        engine = create_async_engine(temp_db_url)
        try:
            async with engine.connect() as conn:
                return bool(
                    await conn.scalar(
                        text(
                            "SELECT EXISTS (SELECT 1 FROM pg_tables "
                            "WHERE schemaname = 'public' AND tablename = :name)"
                        ),
                        {"name": table_name},
                    )
                )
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
        command.upgrade(config, "202612061400_schema_cleanup")
        next_seq, auth_rows = anyio.run(verify_post_upgrade)
        command.upgrade(config, "head")
        absent_at_head = not anyio.run(table_exists, "context_change_log")
        command.downgrade(config, "202612071400_search_perf")
        restored_on_downgrade = anyio.run(table_exists, "context_change_log")
        command.upgrade(config, "head")
        absent_on_reupgrade = not anyio.run(table_exists, "context_change_log")
    finally:
        os.environ["DATABASE_URL"] = previous_url
        anyio.run(drop_temp_db)

    assert next_seq == 43
    assert auth_rows == [("code:active-hash", "active-hash")]
    assert absent_at_head is True
    assert restored_on_downgrade is True
    assert absent_on_reupgrade is True


def test_alembic_head_has_hnsw_stored_fts_and_normalized_alias_indexes() -> None:
    """Head 202612071400_search_perf exposes stored FTS/recall cols, stats, and HNSW."""

    async def scenario() -> tuple[
        str | None,
        dict[str, tuple[str, str]],
        dict[str, str],
        dict[str, str],
        dict[str, str],
        str | None,
        set[str],
    ]:
        database = Database(database_url=os.environ["DATABASE_URL"])
        try:
            async with database.session_factory()() as session:
                version = await session.scalar(
                    text("SELECT version_num FROM alembic_version")
                )
                search_doc_rows = (
                    await session.execute(
                        text(
                            "SELECT table_name, data_type, is_generated "
                            "FROM information_schema.columns "
                            "WHERE table_schema = 'public' "
                            "AND table_name IN ('obsidian_files', 'obsidian_chunks') "
                            "AND column_name = 'search_document'"
                        )
                    )
                ).all()
                recall_col_rows = (
                    await session.execute(
                        text(
                            "SELECT column_name, is_generated "
                            "FROM information_schema.columns "
                            "WHERE table_schema = 'public' "
                            "AND table_name = 'obsidian_files' "
                            "AND column_name LIKE 'recall_%'"
                        )
                    )
                ).all()
                file_index_rows = (
                    await session.execute(
                        text(
                            "SELECT indexname, indexdef FROM pg_indexes "
                            "WHERE schemaname = 'public' "
                            "AND tablename = 'obsidian_files'"
                        )
                    )
                ).all()
                chunk_index_rows = (
                    await session.execute(
                        text(
                            "SELECT indexname, indexdef FROM pg_indexes "
                            "WHERE schemaname = 'public' "
                            "AND tablename = 'obsidian_chunks'"
                        )
                    )
                ).all()
                alias_fn_volatility = await session.scalar(
                    text(
                        "SELECT provolatile::text FROM pg_proc "
                        "WHERE proname = 'obsidian_normalized_aliases'"
                    )
                )
                ext_stats = set(
                    (
                        await session.scalars(
                            text(
                                "SELECT stxname FROM pg_statistic_ext "
                                "WHERE stxname IN ("
                                "'st_obsidian_files_recall_meta', "
                                "'st_obsidian_chunks_embedding_meta')"
                            )
                        )
                    ).all()
                )
                return (
                    None if version is None else str(version),
                    {
                        str(row[0]): (str(row[1]), str(row[2]))
                        for row in search_doc_rows
                    },
                    {str(row[0]): str(row[1]) for row in recall_col_rows},
                    {str(row[0]): str(row[1]) for row in file_index_rows},
                    {str(row[0]): str(row[1]) for row in chunk_index_rows},
                    None if alias_fn_volatility is None else str(alias_fn_volatility),
                    {str(name) for name in ext_stats},
                )
        finally:
            await database.shutdown()

    (
        version,
        search_docs,
        recall_cols,
        file_indexes,
        chunk_indexes,
        alias_fn_volatility,
        ext_stats,
    ) = anyio.run(scenario)

    assert _expected_head() == "202612141700_ops_fp_idx"
    assert version == "202612141700_ops_fp_idx"
    assert search_docs == {
        "obsidian_files": ("tsvector", "ALWAYS"),
        "obsidian_chunks": ("tsvector", "ALWAYS"),
    }
    assert recall_cols == {
        "recall_status": "ALWAYS",
        "recall_scope": "ALWAYS",
        "recall_project": "ALWAYS",
        "recall_workspace_id": "ALWAYS",
        "recall_agent_id": "ALWAYS",
        "recall_user_id": "ALWAYS",
        "recall_session_id": "ALWAYS",
    }
    assert alias_fn_volatility == "i"
    assert (
        "using gin (search_document)"
        in file_indexes["ix_obsidian_files_search_document"].lower()
    )
    assert (
        "using gin (obsidian_normalized_aliases(frontmatter_json))"
        in file_indexes["ix_obsidian_files_normalized_aliases"].lower()
    )
    assert (
        "(index_status, recall_status, recall_scope, recall_project)"
        in file_indexes["ix_obsidian_files_recall_scope"].lower()
    )
    assert (
        "using gin (search_document)"
        in chunk_indexes["ix_obsidian_chunks_search_document"].lower()
    )
    hnsw_def = chunk_indexes["ix_obsidian_chunks_embedding_hnsw"].lower()
    assert "using hnsw (embedding vector_cosine_ops)" in hnsw_def
    assert "m='24'" in hnsw_def
    assert "ef_construction='128'" in hnsw_def
    assert "(note_id, id)" in chunk_indexes["ix_obsidian_chunks_note_id"].lower()
    assert (
        "where (token_count > 0)"
        in chunk_indexes["ix_obsidian_chunks_active_fp_key"].lower()
    )
    assert ext_stats == {
        "st_obsidian_files_recall_meta",
    }


def test_alembic_search_perf_migration_round_trips_upgrade_and_downgrade() -> None:
    """202612071400_search_perf upgrades, downgrades, and re-upgrades cleanly."""
    base_url = os.environ["DATABASE_URL"].rsplit("/", maxsplit=1)[0]
    admin_url = f"{base_url}/postgres"
    temp_db_name = f"alexandria_mig_{uuid4().hex[:12]}"
    temp_db_url = f"{base_url}/{temp_db_name}"
    long_scope_value = "custom_scope_" + ("x" * 35)
    recall_column_names = {
        "recall_status",
        "recall_scope",
        "recall_project",
        "recall_workspace_id",
        "recall_agent_id",
        "recall_user_id",
        "recall_session_id",
    }
    stat_names = {
        "st_obsidian_files_recall_meta",
        "st_obsidian_chunks_embedding_meta",
    }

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

    async def seed_pre_upgrade_rows() -> None:
        engine = create_async_engine(temp_db_url)
        try:
            embedding_literal = "[" + ",".join(["1.0"] + ["0.0"] * 383) + "]"
            async with engine.begin() as conn:
                await conn.execute(
                    text(
                        "INSERT INTO obsidian_files "
                        "(note_id, relative_path, alexandria_type, title, status, tags, "
                        "project, source, content_hash, source_hash, frontmatter_json, "
                        "body, index_status, error_message, size_bytes, modified_at, "
                        "indexed_at) "
                        "VALUES ("
                        "'mig-note-1', 'Alexandria/MigNote.md', 'context', "
                        "'Migration Perf Note', 'active', '[\"evidence\"]'::json, "
                        "'heterarchy-alexandria', 'test', repeat('a', 64), NULL, "
                        "json_build_object("
                        "'scope', CAST(:long_scope AS text), "
                        "'aliases', json_build_array('  Search   Perf Alias ', NULL), "
                        "'report_aliases', 'Scalar Alias'), "
                        "'Migration body with searchperfkeyword.', 'indexed', NULL, "
                        "128, now(), now()), ("
                        "'mig-note-2', 'Alexandria/MigSkill.md', 'skill', "
                        "'Migration Skill Note', '', '[]'::json, "
                        "'  heterarchy-alexandria  ', 'test', repeat('c', 64), NULL, "
                        '\'{"workspace_id": "ws-1", "agent_id": "agent-1"}\'::json, '
                        "'Skill body.', 'indexed', NULL, 64, now(), now())"
                    ),
                    {"long_scope": long_scope_value},
                )
                await conn.execute(
                    text(
                        "INSERT INTO obsidian_chunks "
                        "(id, note_id, chunk_index, heading_path, text, token_count, "
                        "content_hash, embedding, embedding_model, embedding_dimensions, "
                        "created_at) "
                        "VALUES ("
                        "'mig-chunk-1', 'mig-note-1', 0, '# Perf', "
                        "'Chunk text with chunkperfkeyword.', 5, repeat('b', 64), "
                        "CAST(:embedding AS vector(384)), 'test-model', 384, now())"
                    ),
                    {"embedding": embedding_literal},
                )
        finally:
            await engine.dispose()

    async def inspect_schema_state() -> tuple[
        str | None,
        set[str],
        set[str],
        dict[str, str],
        dict[str, str],
        bool,
        set[str],
        int,
    ]:
        engine = create_async_engine(temp_db_url)
        try:
            async with engine.connect() as conn:
                version = await conn.scalar(
                    text("SELECT version_num FROM alembic_version")
                )
                file_cols = set(
                    (
                        await conn.scalars(
                            text(
                                "SELECT column_name FROM information_schema.columns "
                                "WHERE table_schema = 'public' "
                                "AND table_name = 'obsidian_files'"
                            )
                        )
                    ).all()
                )
                chunk_cols = set(
                    (
                        await conn.scalars(
                            text(
                                "SELECT column_name FROM information_schema.columns "
                                "WHERE table_schema = 'public' "
                                "AND table_name = 'obsidian_chunks'"
                            )
                        )
                    ).all()
                )
                file_indexes = {
                    str(row[0]): str(row[1])
                    for row in (
                        await conn.execute(
                            text(
                                "SELECT indexname, indexdef FROM pg_indexes "
                                "WHERE schemaname = 'public' "
                                "AND tablename = 'obsidian_files'"
                            )
                        )
                    ).all()
                }
                chunk_indexes = {
                    str(row[0]): str(row[1])
                    for row in (
                        await conn.execute(
                            text(
                                "SELECT indexname, indexdef FROM pg_indexes "
                                "WHERE schemaname = 'public' "
                                "AND tablename = 'obsidian_chunks'"
                            )
                        )
                    ).all()
                }
                fn_exists = bool(
                    await conn.scalar(
                        text(
                            "SELECT EXISTS (SELECT 1 FROM pg_proc "
                            "WHERE proname = 'obsidian_normalized_aliases')"
                        )
                    )
                )
                ext_stats = {
                    str(name)
                    for name in (
                        await conn.scalars(
                            text(
                                "SELECT stxname FROM pg_statistic_ext "
                                "WHERE stxname IN ("
                                "'st_obsidian_files_recall_meta', "
                                "'st_obsidian_chunks_embedding_meta')"
                            )
                        )
                    ).all()
                }
                chunk_count = int(
                    (await conn.scalar(text("SELECT COUNT(*) FROM obsidian_chunks")))
                    or 0
                )
                return (
                    None if version is None else str(version),
                    file_cols,
                    chunk_cols,
                    file_indexes,
                    chunk_indexes,
                    fn_exists,
                    ext_stats,
                    chunk_count,
                )
        finally:
            await engine.dispose()

    async def inspect_upgraded_backfill() -> tuple[
        bool,
        bool,
        list[str],
        dict[str, tuple[str, str | None, str | None, str | None, str | None]],
    ]:
        engine = create_async_engine(temp_db_url)
        try:
            async with engine.connect() as conn:
                file_matched = bool(
                    await conn.scalar(
                        text(
                            "SELECT search_document @@ "
                            "to_tsquery('simple', 'searchperfkeyword:*') "
                            "FROM obsidian_files WHERE note_id = 'mig-note-1'"
                        )
                    )
                )
                chunk_matched = bool(
                    await conn.scalar(
                        text(
                            "SELECT search_document @@ "
                            "to_tsquery('simple', 'chunkperfkeyword:*') "
                            "FROM obsidian_chunks WHERE id = 'mig-chunk-1'"
                        )
                    )
                )
                aliases = await conn.scalar(
                    text(
                        "SELECT obsidian_normalized_aliases(frontmatter_json) "
                        "FROM obsidian_files WHERE note_id = 'mig-note-1'"
                    )
                )
                recall_rows = (
                    await conn.execute(
                        text(
                            "SELECT note_id, recall_status, recall_scope, "
                            "recall_project, recall_workspace_id, recall_agent_id "
                            "FROM obsidian_files ORDER BY note_id"
                        )
                    )
                ).all()
                return (
                    file_matched,
                    chunk_matched,
                    sorted(aliases or ()),
                    {
                        str(row[0]): (
                            str(row[1]),
                            None if row[2] is None else str(row[2]),
                            None if row[3] is None else str(row[3]),
                            None if row[4] is None else str(row[4]),
                            None if row[5] is None else str(row[5]),
                        )
                        for row in recall_rows
                    },
                )
        finally:
            await engine.dispose()

    previous_url = os.environ["DATABASE_URL"]
    anyio.run(create_temp_db)
    try:
        os.environ["DATABASE_URL"] = temp_db_url
        config = Config()
        config.set_main_option("script_location", "migrations")

        command.upgrade(config, "202612061400_schema_cleanup")
        anyio.run(seed_pre_upgrade_rows)

        command.upgrade(config, "202612071400_search_perf")
        upgraded_state = anyio.run(inspect_schema_state)
        upgraded_backfill = anyio.run(inspect_upgraded_backfill)

        command.downgrade(config, "202612061400_schema_cleanup")
        downgraded_state = anyio.run(inspect_schema_state)

        command.upgrade(config, "202612071400_search_perf")
        reupgraded_state = anyio.run(inspect_schema_state)
        reupgraded_backfill = anyio.run(inspect_upgraded_backfill)
    finally:
        os.environ["DATABASE_URL"] = previous_url
        anyio.run(drop_temp_db)

    expected_recall_rows = {
        "mig-note-1": (
            "active",
            long_scope_value.upper(),
            "heterarchy-alexandria",
            None,
            None,
        ),
        "mig-note-2": (
            "active",
            "PROJECT",
            "heterarchy-alexandria",
            "ws-1",
            "agent-1",
        ),
    }

    for state, backfill in (
        (upgraded_state, upgraded_backfill),
        (reupgraded_state, reupgraded_backfill),
    ):
        (
            version,
            file_cols,
            chunk_cols,
            file_indexes,
            chunk_indexes,
            fn_exists,
            ext_stats,
            chunk_count,
        ) = state
        assert version == "202612071400_search_perf"
        assert "search_document" in file_cols
        assert recall_column_names.issubset(file_cols)
        assert "search_document" in chunk_cols
        assert fn_exists is True
        assert ext_stats == stat_names
        assert chunk_count == 1
        assert "ix_obsidian_files_normalized_aliases" in file_indexes
        assert "ix_obsidian_files_recall_scope" in file_indexes
        hnsw_def = chunk_indexes["ix_obsidian_chunks_embedding_hnsw"].lower()
        assert "m='24'" in hnsw_def
        assert "ef_construction='128'" in hnsw_def
        assert "(note_id, id)" in chunk_indexes["ix_obsidian_chunks_note_id"].lower()
        assert backfill == (
            True,
            True,
            ["scalar alias", "search perf alias"],
            expected_recall_rows,
        )

    (
        down_version,
        down_file_cols,
        down_chunk_cols,
        down_file_indexes,
        down_chunk_indexes,
        down_fn_exists,
        down_ext_stats,
        down_chunk_count,
    ) = downgraded_state
    assert down_version == "202612061400_schema_cleanup"
    assert "search_document" not in down_file_cols
    assert recall_column_names.isdisjoint(down_file_cols)
    assert "search_document" not in down_chunk_cols
    assert down_fn_exists is False
    assert down_ext_stats == set()
    assert down_chunk_count == 1
    assert "ix_obsidian_files_normalized_aliases" not in down_file_indexes
    assert "ix_obsidian_files_recall_scope" not in down_file_indexes
    assert "ix_obsidian_chunks_embedding_hnsw" not in down_chunk_indexes
    assert (
        "to_tsvector" in down_file_indexes["ix_obsidian_files_search_document"].lower()
    )
    assert (
        "to_tsvector"
        in down_chunk_indexes["ix_obsidian_chunks_search_document"].lower()
    )
    assert "(note_id)" in down_chunk_indexes["ix_obsidian_chunks_note_id"].lower()
    assert (
        "(note_id, id)" not in down_chunk_indexes["ix_obsidian_chunks_note_id"].lower()
    )


def test_alembic_pg_maintenance_jobs_migration_upgrades_and_downgrades_reversibly() -> (
    None
):
    """202612140030_pg_maint_jobs drops maintenance_job_payloads, creates maintenance_jobs, and downgrades cleanly."""
    base_url = os.environ["DATABASE_URL"]
    admin_url = base_url.rsplit("/", maxsplit=1)[0] + "/postgres"
    temp_db_name = f"alexandria_maint_mig_{uuid4().hex[:12]}"
    temp_db_url = base_url.rsplit("/", maxsplit=1)[0] + f"/{temp_db_name}"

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

    async def inspect_state() -> tuple[
        str | None,
        set[str],
        set[str],
        dict[str, str],
        set[str],
    ]:
        engine = create_async_engine(temp_db_url)
        try:
            async with engine.connect() as conn:
                version = await conn.scalar(
                    text("SELECT version_num FROM alembic_version")
                )
                tables = set(
                    (
                        await conn.scalars(
                            text(
                                "SELECT tablename FROM pg_tables "
                                "WHERE schemaname = 'public' "
                                "AND tablename IN ('maintenance_job_payloads', 'maintenance_jobs')"
                            )
                        )
                    ).all()
                )
                columns = set(
                    (
                        await conn.scalars(
                            text(
                                "SELECT column_name FROM information_schema.columns "
                                "WHERE table_schema = 'public' "
                                "AND table_name = 'maintenance_jobs'"
                            )
                        )
                    ).all()
                )
                indexes = {
                    str(row[0]): str(row[1])
                    for row in (
                        await conn.execute(
                            text(
                                "SELECT indexname, indexdef FROM pg_indexes "
                                "WHERE schemaname = 'public' "
                                "AND tablename IN ('maintenance_jobs', 'maintenance_job_payloads')"
                            )
                        )
                    ).all()
                }
                constraints = set(
                    (
                        await conn.scalars(
                            text(
                                "SELECT conname FROM pg_constraint "
                                "WHERE conrelid = to_regclass('public.maintenance_jobs')"
                            )
                        )
                    ).all()
                )
                return (
                    None if version is None else str(version),
                    tables,
                    columns,
                    indexes,
                    constraints,
                )
        finally:
            await engine.dispose()

    previous_url = os.environ["DATABASE_URL"]
    anyio.run(create_temp_db)
    try:
        os.environ["DATABASE_URL"] = temp_db_url
        config = Config()
        config.set_main_option("script_location", "migrations")

        command.upgrade(config, "202612081200_drop_changelog")
        before_state = anyio.run(inspect_state)

        command.upgrade(config, "202612140030_pg_maint_jobs")
        upgraded_state = anyio.run(inspect_state)

        command.downgrade(config, "202612081200_drop_changelog")
        downgraded_state = anyio.run(inspect_state)

        command.upgrade(config, "202612140030_pg_maint_jobs")
        reupgraded_state = anyio.run(inspect_state)
    finally:
        os.environ["DATABASE_URL"] = previous_url
        anyio.run(drop_temp_db)

    expected_columns = {
        "job_id",
        "kind",
        "status",
        "requested_by",
        "source_id",
        "dedup_key",
        "batch_limit",
        "force",
        "attempt",
        "max_attempts",
        "available_at",
        "lease_owner",
        "lease_expires_at",
        "started_at",
        "finished_at",
        "result_json",
        "last_error",
        "created_at",
        "updated_at",
    }

    for pre_state in (before_state, downgraded_state):
        version, tables, columns, indexes, _constraints = pre_state
        assert version == "202612081200_drop_changelog"
        assert tables == {"maintenance_job_payloads"}
        assert columns == set()
        assert "ix_maintenance_job_payloads_kind" in indexes

    for head_state in (upgraded_state, reupgraded_state):
        version, tables, columns, indexes, constraints = head_state
        assert version == "202612140030_pg_maint_jobs"
        assert tables == {"maintenance_jobs"}
        assert columns == expected_columns
        assert "ck_maintenance_jobs_status" in constraints
        assert "ix_maintenance_jobs_status_available_at_created_at" in indexes
        assert (
            "(status, available_at, created_at)"
            in indexes["ix_maintenance_jobs_status_available_at_created_at"]
        )
        assert "ix_maintenance_jobs_dedup_key_created_at" in indexes
        assert (
            "(dedup_key, created_at)"
            in indexes["ix_maintenance_jobs_dedup_key_created_at"]
        )


def test_alembic_slim_chunks_and_indexes_migration_round_trips_upgrade_and_downgrade() -> (
    None
):
    """202612141230_slim_chunks backfills legacy fingerprints, slims columns/indexes, and downgrades cleanly."""
    base_url = os.environ["DATABASE_URL"].rsplit("/", maxsplit=1)[0]
    admin_url = f"{base_url}/postgres"
    temp_db_name = f"alexandria_slim_mig_{uuid4().hex[:12]}"
    temp_db_url = f"{base_url}/{temp_db_name}"
    canonical_fp_key = (
        '{"dimensions":384,"document_input_format":"v1","model":"e5-small",'
        '"normalize":true,"pooling_mode":"mean","provider":"fastembed",'
        '"provider_version":"1.2"}'
    )
    dropped_chunk_cols = {
        "embedding_model",
        "embedding_dimensions",
        "embedding_provider",
        "embedding_provider_version",
        "embedding_pooling_mode",
        "embedding_normalize",
    }
    dropped_file_indexes = {
        "ix_obsidian_files_relative_path",
        "ix_obsidian_files_alexandria_type",
        "ix_obsidian_files_status",
        "ix_obsidian_files_content_hash",
        "ix_obsidian_files_project",
        "ix_obsidian_files_index_status",
    }
    dropped_edge_indexes = {
        "ix_obsidian_edges_relation",
        "ix_obsidian_edges_source_kind",
        "ix_obsidian_edges_target_path",
    }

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

    async def seed_pre_upgrade_rows() -> None:
        engine = create_async_engine(temp_db_url)
        try:
            embedding_literal = "[" + ",".join(["1.0"] + ["0.0"] * 383) + "]"
            async with engine.begin() as conn:
                await conn.execute(
                    text(
                        "INSERT INTO obsidian_files "
                        "(note_id, relative_path, alexandria_type, title, status, tags, "
                        "project, source, content_hash, source_hash, frontmatter_json, "
                        "body, index_status, error_message, size_bytes, modified_at, indexed_at) "
                        "VALUES ("
                        "'slim-note-1', 'Alexandria/SlimNote.md', 'context', "
                        "'Slim Migration Note', 'active', '[]'::json, "
                        "'heterarchy-alexandria', 'test', repeat('a', 64), NULL, "
                        "'{\"scope\": \"PROJECT\"}'::json, 'Slim body.', 'indexed', "
                        "NULL, 32, now(), now()), ("
                        "'slim-ops-prefixed', 'Alexandria/_Ops/Reports/ops-report.md', 'execution_record', "
                        "'Ops Report', 'active', '[]'::json, "
                        "'heterarchy-alexandria', 'test', repeat('b', 64), NULL, "
                        "'{}'::json, 'Ops body.', 'indexed', "
                        "NULL, 32, now(), now()), ("
                        "'slim-ops-root', '_Ops/Transcripts/root-ops.md', 'execution_record', "
                        "'Root Ops', 'active', '[]'::json, "
                        "'heterarchy-alexandria', 'test', repeat('c', 64), NULL, "
                        "'{}'::json, 'Root ops body.', 'indexed', "
                        "NULL, 32, now(), now())"
                    )
                )
                await conn.execute(
                    text(
                        "INSERT INTO obsidian_chunks "
                        "(id, note_id, chunk_index, heading_path, text, token_count, "
                        "content_hash, embedding, embedding_model, embedding_dimensions, "
                        "embedding_provider, embedding_provider_version, "
                        "embedding_pooling_mode, embedding_normalize, "
                        "embedding_fingerprint_key, created_at) "
                        "VALUES "
                        "('slim-legacy', 'slim-note-1', 0, '# Legacy', 'Legacy chunk.', 2, "
                        "repeat('1', 64), CAST(:embedding AS vector(384)), 'legacy-model', 384, "
                        "'legacy-prov', '0.9', 'cls', false, NULL, now()), "
                        "('slim-canonical', 'slim-note-1', 1, '# Canonical', 'Canonical chunk.', 2, "
                        "repeat('2', 64), CAST(:embedding AS vector(384)), 'e5-small', 384, "
                        "'fastembed', '1.2', 'mean', true, :canonical_fp, now()), "
                        "('slim-pending', 'slim-note-1', 2, '# Pending', 'Pending chunk.', 2, "
                        "repeat('3', 64), NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, now()), "
                        "('slim-nonjson', 'slim-note-1', 3, '# NonJson', 'Synthetic chunk.', 2, "
                        "repeat('4', 64), CAST(:embedding AS vector(384)), NULL, NULL, "
                        "NULL, NULL, NULL, NULL, 'fp-non-json', now()), "
                        "('slim-ops-chunk-1', 'slim-ops-prefixed', 0, '# Ops', 'Ops chunk.', 2, "
                        "repeat('5', 64), NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, now()), "
                        "('slim-ops-chunk-2', 'slim-ops-root', 0, '# Root Ops', 'Root ops chunk.', 2, "
                        "repeat('6', 64), NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, now())"
                    ),
                    {
                        "embedding": embedding_literal,
                        "canonical_fp": canonical_fp_key,
                    },
                )
        finally:
            await engine.dispose()

    async def inspect_slim_state() -> tuple[
        str | None,
        bool,
        set[str],
        set[str],
        set[str],
        set[str],
        set[str],
        dict[str, str | None],
    ]:
        engine = create_async_engine(temp_db_url)
        try:
            async with engine.connect() as conn:
                version = await conn.scalar(
                    text("SELECT version_num FROM alembic_version")
                )
                projection_table_present = bool(
                    await conn.scalar(
                        text(
                            "SELECT to_regclass('public.context_projection_integrity_snapshot') IS NOT NULL"
                        )
                    )
                )
                chunk_cols = set(
                    (
                        await conn.scalars(
                            text(
                                "SELECT column_name FROM information_schema.columns "
                                "WHERE table_schema = 'public' "
                                "AND table_name = 'obsidian_chunks'"
                            )
                        )
                    ).all()
                )
                file_indexes = set(
                    (
                        await conn.scalars(
                            text(
                                "SELECT indexname FROM pg_indexes "
                                "WHERE schemaname = 'public' "
                                "AND tablename = 'obsidian_files'"
                            )
                        )
                    ).all()
                )
                chunk_indexes = set(
                    (
                        await conn.scalars(
                            text(
                                "SELECT indexname FROM pg_indexes "
                                "WHERE schemaname = 'public' "
                                "AND tablename = 'obsidian_chunks'"
                            )
                        )
                    ).all()
                )
                edge_indexes = set(
                    (
                        await conn.scalars(
                            text(
                                "SELECT indexname FROM pg_indexes "
                                "WHERE schemaname = 'public' "
                                "AND tablename = 'obsidian_edges'"
                            )
                        )
                    ).all()
                )
                ext_stats = set(
                    (
                        await conn.scalars(
                            text(
                                "SELECT stxname FROM pg_statistic_ext "
                                "WHERE stxname IN ("
                                "'st_obsidian_files_recall_meta', "
                                "'st_obsidian_chunks_embedding_meta')"
                            )
                        )
                    ).all()
                )
                fp_rows = (
                    await conn.execute(
                        text(
                            "SELECT id, embedding_fingerprint_key "
                            "FROM obsidian_chunks ORDER BY id"
                        )
                    )
                ).all()
                return (
                    None if version is None else str(version),
                    projection_table_present,
                    chunk_cols,
                    file_indexes,
                    chunk_indexes,
                    edge_indexes,
                    ext_stats,
                    {
                        str(row[0]): (None if row[1] is None else str(row[1]))
                        for row in fp_rows
                    },
                )
        finally:
            await engine.dispose()

    async def inspect_downgraded_rows() -> dict[
        str,
        tuple[str | None, int | None, str | None, str | None, str | None, bool | None],
    ]:
        engine = create_async_engine(temp_db_url)
        try:
            async with engine.connect() as conn:
                rows = (
                    await conn.execute(
                        text(
                            "SELECT id, embedding_model, embedding_dimensions, "
                            "embedding_provider, embedding_provider_version, "
                            "embedding_pooling_mode, embedding_normalize "
                            "FROM obsidian_chunks ORDER BY id"
                        )
                    )
                ).all()
                return {
                    str(row[0]): (
                        row[1],
                        row[2],
                        row[3],
                        row[4],
                        row[5],
                        row[6],
                    )
                    for row in rows
                }
        finally:
            await engine.dispose()

    previous_url = os.environ["DATABASE_URL"]
    anyio.run(create_temp_db)
    try:
        os.environ["DATABASE_URL"] = temp_db_url
        config = Config()
        config.set_main_option("script_location", "migrations")

        command.upgrade(config, "202612140030_pg_maint_jobs")
        anyio.run(seed_pre_upgrade_rows)

        command.upgrade(config, "head")
        upgraded_state = anyio.run(inspect_slim_state)

        command.downgrade(config, "202612141345_slim_idx")
        ops_step_down_state = anyio.run(inspect_slim_state)

        command.downgrade(config, "202612141230_slim_chunks")
        step_down_state = anyio.run(inspect_slim_state)

        command.downgrade(config, "202612140030_pg_maint_jobs")
        downgraded_state = anyio.run(inspect_slim_state)
        downgraded_rows = anyio.run(inspect_downgraded_rows)

        command.upgrade(config, "head")
        reupgraded_state = anyio.run(inspect_slim_state)
    finally:
        os.environ["DATABASE_URL"] = previous_url
        anyio.run(drop_temp_db)

    for head_state in (upgraded_state, reupgraded_state):
        (
            version,
            projection_table_present,
            chunk_cols,
            file_indexes,
            chunk_indexes,
            edge_indexes,
            ext_stats,
            fp_by_id,
        ) = head_state
        assert version == "202612141700_ops_fp_idx"
        assert not projection_table_present
        assert dropped_chunk_cols.isdisjoint(chunk_cols)
        assert {
            "embedding",
            "embedding_fingerprint_key",
            "embedding_indexed_at",
        }.issubset(chunk_cols)
        assert "ix_obsidian_chunks_embedding_model_dimensions" not in chunk_indexes
        assert "ix_obsidian_chunks_embedding_fingerprint_key" not in chunk_indexes
        assert {
            "ix_obsidian_chunks_active_fp_key",
            "ix_obsidian_chunks_embedding_hnsw",
            "ix_obsidian_chunks_search_document",
            "ix_obsidian_chunks_note_id",
        }.issubset(chunk_indexes)
        assert dropped_file_indexes.isdisjoint(file_indexes)
        assert {
            "uq_obsidian_files_path",
            "ix_obsidian_files_search_document",
            "ix_obsidian_files_normalized_aliases",
            "ix_obsidian_files_recall_scope",
        }.issubset(file_indexes)
        assert dropped_edge_indexes.isdisjoint(edge_indexes)
        assert {
            "ix_obsidian_edges_source_note_id",
            "ix_obsidian_edges_target_note_id",
        }.issubset(edge_indexes)
        assert ext_stats == {"st_obsidian_files_recall_meta"}
        assert "slim-ops-chunk-1" not in fp_by_id
        assert "slim-ops-chunk-2" not in fp_by_id
        assert fp_by_id["slim-legacy"] is not None
        assert '"legacy-model"' in fp_by_id["slim-legacy"]
        assert fp_by_id["slim-canonical"] == canonical_fp_key
        assert fp_by_id["slim-pending"] is None
        assert fp_by_id["slim-nonjson"] == "fp-non-json"

    (
        ops_step_version,
        _ops_proj,
        _ops_chunk_cols,
        _ops_file_indexes,
        ops_chunk_indexes,
        _ops_edge_indexes,
        _ops_ext_stats,
        _ops_fp,
    ) = ops_step_down_state
    assert ops_step_version == "202612141345_slim_idx"
    assert "ix_obsidian_chunks_active_fp_key" not in ops_chunk_indexes
    assert "ix_obsidian_chunks_embedding_fingerprint_key" in ops_chunk_indexes

    (
        step_version,
        _step_proj,
        _step_chunk_cols,
        step_file_indexes,
        _step_chunk_indexes,
        step_edge_indexes,
        _step_ext_stats,
        _step_fp,
    ) = step_down_state
    assert step_version == "202612141230_slim_chunks"
    assert {"ix_obsidian_files_project", "ix_obsidian_files_index_status"}.issubset(
        step_file_indexes
    )
    assert "ix_obsidian_edges_target_path" in step_edge_indexes

    (
        down_version,
        down_projection_table_present,
        down_chunk_cols,
        down_file_indexes,
        down_chunk_indexes,
        down_edge_indexes,
        down_ext_stats,
        _down_fp,
    ) = downgraded_state
    assert down_version == "202612140030_pg_maint_jobs"
    assert down_projection_table_present
    assert dropped_chunk_cols.issubset(down_chunk_cols)
    assert "ix_obsidian_chunks_embedding_model_dimensions" in down_chunk_indexes
    assert dropped_file_indexes.issubset(down_file_indexes)
    assert dropped_edge_indexes.issubset(down_edge_indexes)
    assert down_ext_stats == {
        "st_obsidian_files_recall_meta",
        "st_obsidian_chunks_embedding_meta",
    }
    assert downgraded_rows["slim-legacy"] == (
        "legacy-model",
        384,
        "legacy-prov",
        "0.9",
        "cls",
        False,
    )
    assert downgraded_rows["slim-canonical"] == (
        "e5-small",
        384,
        "fastembed",
        "1.2",
        "mean",
        True,
    )
    assert downgraded_rows["slim-pending"] == (None, None, None, None, None, None)
    assert downgraded_rows["slim-nonjson"] == (None, None, None, None, None, None)
