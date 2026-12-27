"""PostgreSQL search SQL compilation contracts."""

from __future__ import annotations


from app.obsidian.infrastructure.repositories.obsidian_fts import (
    build_obsidian_fts_query,
)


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
