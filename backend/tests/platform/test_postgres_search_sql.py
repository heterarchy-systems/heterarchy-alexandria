"""PostgreSQL search SQL compilation contracts."""

from __future__ import annotations

from sqlalchemy.dialects import postgresql
from sqlalchemy.sql.elements import ClauseElement

from app.memory.domain.contracts.context_recall_contracts import (
    validated_scope_identity,
)
from app.memory.domain.event_enum.context_enums import ContextScope
from app.memory.infrastructure.repositories.contexts.search.obsidian_recall_policy import (
    obsidian_scope_recall_clause,
)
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
        alexandria_type=None,
        excluded_alexandria_types=None,
        included_statuses=None,
        excluded_path_prefixes=None,
        extra_file_predicate=None,
        original_query_text=None,
    )

    assert query is not None
    sql = _compile(query.statement)
    lowered = sql.lower()

    assert "obsidian_fts_alias_notes as materialized" in lowered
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
    query = build_obsidian_fts_query(
        "How to rebuild the graph",
        limit=5,
        alexandria_type=None,
        excluded_alexandria_types=None,
        included_statuses=None,
        excluded_path_prefixes=None,
        project=None,
        tags=None,
        extra_file_predicate=None,
        original_query_text=None,
    )

    assert query is not None
    assert "How & to & rebuild:* & the & graph:*" in query.parameters.values()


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
        alexandria_type=None,
        excluded_alexandria_types=None,
        excluded_path_prefixes=None,
        project=None,
        tags=None,
        original_query_text=None,
    )

    assert query is not None
    lowered = _compile(query.statement).lower()

    assert "obsidian_files.recall_status in" in lowered
    assert "obsidian_files.recall_scope" in lowered
    assert "obsidian_files.recall_project" in lowered
    assert "obsidian_files.recall_workspace_id" in lowered
    assert "obsidian_files.recall_visibility" in lowered
    assert "json_extract_path_text" not in lowered
