"""PostgreSQL search SQL compilation contracts."""

from __future__ import annotations

from sqlalchemy import bindparam
from sqlalchemy.dialects import postgresql
from sqlalchemy.sql.elements import ClauseElement

from app.memory.domain.contracts.context_recall_contracts import (
    validated_scope_identity,
)
from app.memory.domain.event_enum.context_enums import ContextScope
from app.memory.infrastructure.repositories.contexts.search.obsidian_recall_policy import (
    obsidian_scope_recall_clause,
)
from app.obsidian.infrastructure.models.obsidian_index_models import ObsidianFileORM
from app.obsidian.infrastructure.repositories.obsidian_fts import (
    build_obsidian_fts_query,
)


def _compile(statement: ClauseElement) -> str:
    return str(statement.compile(dialect=postgresql.dialect()))


def test_postgres_obsidian_fts_uses_base_tables_and_jsonb_tags() -> None:
    """Obsidian search should use stored tsvectors, alias GIN, and materialized CTEs."""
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
    assert "obsidian_fts_alias_notes as materialized" in lowered
    assert "obsidian_fts_chunk_matches as materialized" in lowered
    assert "obsidian_fts_note_scores as materialized" in lowered
    assert "obsidian_fts_candidate_notes" in lowered
    assert "obsidian_chunks.search_document" in lowered
    assert "obsidian_files.search_document" in lowered
    assert "obsidian_normalized_aliases(obsidian_files.frontmatter_json) @>" in lowered
    assert "cast(obsidian_files.tags as jsonb) @>" in lowered
    assert "lower(trim(obsidian_files.title))" in lowered
    assert "union" in lowered
    assert query.parameters["exact_title"] == "운영 안정성"
    assert query.parameters["exact_alias"] == "운영 안정성"
    assert "to_tsvector" not in lowered
    assert "obsidian_chunk_fts" not in lowered
    assert "json_each" not in lowered
    assert " match " not in lowered


def test_postgres_obsidian_fts_matches_function_words_exactly() -> None:
    """Function words must not prefix-expand into huge GIN posting lists."""
    query = build_obsidian_fts_query("How to rebuild the graph", limit=5)

    assert query is not None
    assert "How & to & rebuild:* & the & graph:*" in query.parameters.values()


def test_postgres_obsidian_fts_pushes_extra_file_predicate_into_ctes() -> None:
    """Caller file predicates should be pushed inside alias, chunk, and note CTEs."""
    extra_predicate = ObsidianFileORM.source == bindparam("extra_source_sentinel")
    query = build_obsidian_fts_query(
        "운영 안정성",
        limit=5,
        project="heterarchy-alexandria",
        extra_file_predicate=extra_predicate,
    )

    assert query is not None
    lowered = _compile(query.statement).lower()
    predicate_sql = "obsidian_files.source = %(extra_source_sentinel)s"

    cte_markers = sorted(
        (
            (lowered.index("obsidian_fts_alias_notes as materialized"), "alias_notes"),
            (
                lowered.index("obsidian_fts_chunk_matches as materialized"),
                "chunk_matches",
            ),
            (lowered.index("obsidian_fts_note_scores as materialized"), "note_scores"),
        )
    )
    final_select_start = lowered.index(
        "select obsidian_chunks.id, obsidian_chunks.note_id",
        cte_markers[-1][0],
    )
    sections = {
        name: lowered[
            start : (
                cte_markers[index + 1][0]
                if index + 1 < len(cte_markers)
                else final_select_start
            )
        ]
        for index, (start, name) in enumerate(cte_markers)
    }

    assert predicate_sql in sections["alias_notes"]
    assert predicate_sql in sections["chunk_matches"]
    assert sections["note_scores"].count(predicate_sql) >= 2


def test_postgres_recall_filters_use_stored_recall_columns_without_json_parsing() -> (
    None
):
    """Scoped FTS and scope predicates should target stored recall_* columns."""
    scope_filter = validated_scope_identity(
        (ContextScope.PROJECT, ContextScope.GLOBAL),
        "heterarchy-alexandria",
        None,
        None,
        None,
        None,
    )
    scope_predicate = obsidian_scope_recall_clause(scope_filter)
    query = build_obsidian_fts_query(
        "운영 안정성",
        limit=5,
        included_statuses=["current", "active"],
        extra_file_predicate=scope_predicate,
    )

    assert query is not None
    lowered = _compile(query.statement).lower()

    assert "obsidian_files.recall_status in" in lowered
    assert "obsidian_files.recall_scope" in lowered
    assert "obsidian_files.recall_project" in lowered
    assert "obsidian_files.recall_workspace_id" in lowered
    assert "json_extract_path_text" not in lowered
