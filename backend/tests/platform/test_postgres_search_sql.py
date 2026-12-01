"""PostgreSQL search SQL compilation contracts."""

from __future__ import annotations

from sqlalchemy.dialects import postgresql
from sqlalchemy.sql.elements import ClauseElement

from app.obsidian.infrastructure.repositories.obsidian_fts import (
    build_obsidian_fts_query,
)


def _compile(statement: ClauseElement) -> str:
    return str(statement.compile(dialect=postgresql.dialect()))


def test_postgres_obsidian_fts_uses_base_tables_and_jsonb_tags() -> None:
    """Obsidian search should avoid SQLite virtual tables on PostgreSQL."""
    query = build_obsidian_fts_query(
        "운영 안정성",
        limit=5,
        project="heterarchy-alexandria",
        tags=("evidence",),
    )

    assert query is not None
    sql = _compile(query.statement)
    lowered = sql.lower()

    assert "from obsidian_chunks join obsidian_files" in lowered
    assert "obsidian_fts_note_scores as materialized" in lowered
    assert "obsidian_fts_alias_notes as materialized" in lowered
    assert (
        "coalesce(obsidian_chunks.heading_path, '') || ' ' || obsidian_chunks.text"
        in sql
    )
    assert "cast(obsidian_files.tags as jsonb) @>" in lowered
    assert "lower(trim(obsidian_files.title))" in lowered
    assert "union" in lowered
    assert "obsidian_fts_candidates" in lowered
    assert query.parameters["exact_title"] == "운영 안정성"
    assert "obsidian_chunk_fts" not in lowered
    assert "json_each" not in lowered
    assert "match" not in lowered
