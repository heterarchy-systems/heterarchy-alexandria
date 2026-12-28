"""Normalize caller input into FTS tsquery text and file-level predicates."""

from __future__ import annotations

from collections.abc import Sequence
from typing import cast

from sqlalchemy import Text, bindparam, cast as sql_cast, func
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, array as pg_array
from sqlalchemy.sql.elements import ColumnElement

from app.obsidian.domain.contracts.obsidian_contracts import ObsidianSearchQuery
from app.obsidian.domain.event_enum.obsidian_enums import ObsidianIndexStatus
from app.obsidian.infrastructure.models.obsidian_index_models import ObsidianFileORM
from app.shared.search.retrieval_query_variants import bounded_fts_tokens

# Prefix-matching these expands to huge GIN posting lists ("to:*", "and:*") and
# dominated long natural-language queries (46 of 56 ms measured 2026-12-19), so
# they match exactly instead.
# fmt: off
EXACT_MATCH_FTS_TOKENS = frozenset({
    "a", "an", "and", "are", "as", "at", "be", "by", "do", "does", "for", "from",
    "how", "in", "is", "it", "of", "on", "or", "that", "the", "this", "to", "was",
    "what", "when", "where", "which", "who", "why", "with",
})
# fmt: on

type ObsidianFtsParameter = str | int | list[str] | list[int]


def normalized_tsquery_text(query_text: str) -> str | None:
    """Tokenize one raw query into an AND tsquery, prefix-matching content tokens."""
    tokens = bounded_fts_tokens(query_text)
    return (
        " & ".join(
            token if token.lower() in EXACT_MATCH_FTS_TOKENS else f"{token}:*"
            for token in tokens
        )
        if tokens
        else None
    )


def note_search_conditions(query: ObsidianSearchQuery) -> list[ColumnElement[bool]]:
    """Use identical metadata filters for recent and full-text note search."""
    file = ObsidianFileORM
    conditions = [file.index_status == ObsidianIndexStatus.INDEXED.value]
    if query.alexandria_type is not None:
        conditions.append(file.alexandria_type == query.alexandria_type.value)
    if query.excluded_alexandria_types:
        conditions.append(
            file.alexandria_type.not_in(
                [t.value for t in query.excluded_alexandria_types]
            )
        )
    if query.project is not None:
        conditions.append(file.project == query.project)
    if query.tags:
        conditions.append(sql_cast(file.tags, JSONB).contains(list(query.tags)))
    return conditions


def exact_alias_match() -> ColumnElement[bool]:
    """Return an indexable exact match over scalar or array alias frontmatter."""
    alias_array = sql_cast(
        pg_array([bindparam("exact_alias", type_=Text)]), ARRAY(Text)
    )
    expr = func.obsidian_normalized_aliases(ObsidianFileORM.frontmatter_json).op("@>")(
        alias_array
    )
    return cast(ColumnElement[bool], expr)


def normalized_alias(value: str) -> str:
    """Normalize one alias lookup using canonical whitespace and case rules."""
    return " ".join(value.casefold().split())


def fts_parameters(
    query_texts: Sequence[str], original_query_text: str | None, limit: int
) -> dict[str, ObsidianFtsParameter] | None:
    """Bind normalized tsqueries along with their first original positions."""
    deduped: dict[str, int] = {}
    for order, raw_variant in enumerate(query_texts):
        normalized = normalized_tsquery_text(raw_variant)
        if normalized is not None:
            deduped.setdefault(normalized, order)
    if not deduped:
        return None
    exact_text = (
        original_query_text
        if original_query_text is not None
        else query_texts[next(iter(deduped.values()))]
    )
    parameters: dict[str, ObsidianFtsParameter] = {
        "exact_title": exact_text.strip().lower(),
        "exact_alias": normalized_alias(exact_text),
        "limit": limit,
    }
    if len(query_texts) == 1:
        parameters["query"] = next(iter(deduped))
        return parameters
    # A & B already covers A & B & C in the OR prefilter. Keep every original
    # variant for first-match selection and ranking.
    groups = {frozenset(tsq.split(" & ")): tsq for tsq in deduped}
    parameters["combined_query"] = " | ".join(
        f"({tsq})"
        for terms, tsq in groups.items()
        if not any(other < terms for other in groups)
    )
    parameters["variant_orders"] = list(deduped.values())
    parameters["variant_queries"] = list(deduped)
    return parameters
