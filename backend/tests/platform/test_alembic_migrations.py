"""PostgreSQL Alembic head and schema contracts."""

from __future__ import annotations

import os

import anyio
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import text

from app.shared.infrastructure.database import Database


def _expected_head() -> str:
    config = Config("alembic.ini")
    config.set_main_option("script_location", "migrations")
    head = ScriptDirectory.from_config(config).get_current_head()
    assert head is not None
    return head


def test_alembic_head_has_hnsw_stored_fts_and_normalized_alias_indexes() -> None:
    """Verify production retrieval columns and indexes on a migrated database."""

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

    assert version == _expected_head()
    assert search_docs == {
        "obsidian_files": ("tsvector", "ALWAYS"),
        "obsidian_chunks": ("tsvector", "ALWAYS"),
    }
    assert recall_cols == {
        "recall_visibility": "ALWAYS",
        "recall_is_daily": "ALWAYS",
        "recall_created_at": "ALWAYS",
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
    pending = chunk_indexes["ix_obsidian_chunks_pending"].lower()
    assert (
        "(embedding_indexed_at nulls first, created_at, id) include (note_id)"
        in pending
    )
    assert "token_count > 0" in pending
    assert (
        "embedding is null" in pending
        and "embedding_fingerprint_key is null" in pending
    )
    assert ext_stats == {
        "st_obsidian_files_recall_meta",
    }
