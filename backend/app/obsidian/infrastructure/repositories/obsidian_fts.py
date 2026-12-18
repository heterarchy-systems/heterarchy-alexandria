"""PostgreSQL full-text helpers for Obsidian vault search."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import cast

from sqlalchemy import (
    CTE,
    Integer,
    Select,
    Text,
    bindparam,
    case,
    cast as sql_cast,
    func,
    literal_column,
    or_,
    select,
    union,
    union_all,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, array as pg_array
from sqlalchemy.sql.elements import ColumnElement

from app.obsidian.domain.event_enum.obsidian_enums import AlexandriaNoteType
from app.obsidian.infrastructure.models.obsidian_index_models import (
    ObsidianChunkORM,
    ObsidianFileORM,
)
from app.shared.utils.text_metrics import extract_word_tokens

MAX_FTS_TOKEN_COUNT = 32
MAX_FTS_TOKEN_LENGTH = 64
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
EXACT_TITLE_FTS_RANK_BOOST = 1.0
EXACT_ALIAS_FTS_RANK_BOOST = 1.0

type ObsidianFtsRow = tuple[str, str, float]
type ObsidianFtsStatement = Select[ObsidianFtsRow]
type ObsidianFtsBatchRow = tuple[str, str, float, int]
type ObsidianFtsBatchStatement = Select[ObsidianFtsBatchRow]
type ObsidianFtsParameter = str | int | list[str]


@dataclass(slots=True)
class ObsidianFtsQuery:
    """SQL statement and parameters for one Obsidian PostgreSQL FTS query."""

    statement: ObsidianFtsStatement
    parameters: Mapping[str, ObsidianFtsParameter]

    def __post_init__(self) -> None:
        """Freeze SQL bind parameters after query construction."""
        self.parameters = MappingProxyType(dict(self.parameters))


@dataclass(slots=True)
class ObsidianFtsBatchQuery:
    """SQL statement and parameters for a multi-variant Obsidian FTS batch query."""

    statement: ObsidianFtsBatchStatement
    parameters: Mapping[str, ObsidianFtsParameter]

    def __post_init__(self) -> None:
        """Freeze SQL bind parameters after query construction."""
        self.parameters = MappingProxyType(dict(self.parameters))


def build_obsidian_fts_query(
    query_text: str,
    limit: int,
    alexandria_type: AlexandriaNoteType | None = None,
    excluded_alexandria_types: Sequence[AlexandriaNoteType] | None = None,
    excluded_statuses: list[str] | None = None,
    included_statuses: list[str] | None = None,
    excluded_path_prefixes: list[str] | None = None,
    project: str | None = None,
    tags: Sequence[str] | None = None,
    *,
    extra_file_predicate: ColumnElement[bool] | None = None,
    original_query_text: str | None = None,
) -> ObsidianFtsQuery | None:
    """Build a bound PostgreSQL full-text query from validated search input.

    Args:
        query_text: User search text.
        limit: Maximum number of ranked chunk matches.
        alexandria_type: Optional note type filter.
        excluded_alexandria_types: Note types to exclude.
        excluded_statuses: Note statuses to exclude.
        included_statuses: Note statuses to include.
        excluded_path_prefixes: Vault path prefixes to exclude.
        project: Optional project filter.
        tags: Optional required tags.
        extra_file_predicate: Optional additional filter over ``obsidian_files``
            pushed into candidate selection and note scoring.
        original_query_text: Optional unreduced user query text used for exact
            title and alias boost matching instead of a reduced query variant.

    Returns:
        Bound PostgreSQL FTS query, or None when no searchable tokens remain.
    """
    normalized = _normalized_tsquery_text(query_text)
    if normalized is None:
        return None
    query = func.to_tsquery(literal_column("'simple'"), bindparam("query"))
    exact_text = original_query_text if original_query_text is not None else query_text
    parameters: dict[str, ObsidianFtsParameter] = {
        "query": normalized,
        "exact_title": exact_text.strip().lower(),
        "exact_alias": _normalized_alias(exact_text),
        "limit": limit,
        "indexed_status": "indexed",
    }
    file_conditions = _build_file_conditions(
        parameters,
        alexandria_type,
        excluded_alexandria_types,
        excluded_statuses,
        included_statuses,
        excluded_path_prefixes,
        project,
        tags,
        extra_file_predicate,
    )
    alias_notes = _alias_notes_cte(file_conditions)
    chunk_matches = (
        select(
            ObsidianChunkORM.id.label("chunk_id"),
            ObsidianChunkORM.note_id.label("note_id"),
            func.ts_rank_cd(ObsidianChunkORM.search_document, query).label(
                "chunk_rank"
            ),
        )
        .join(ObsidianFileORM, ObsidianFileORM.note_id == ObsidianChunkORM.note_id)
        .where(ObsidianChunkORM.search_document.op("@@")(query), *file_conditions)
        .cte("obsidian_fts_chunk_matches")
        .prefix_with("MATERIALIZED")
    )
    candidate_notes = union(
        select(ObsidianFileORM.note_id).where(
            ObsidianFileORM.search_document.op("@@")(query), *file_conditions
        ),
        select(alias_notes.c.note_id),
        select(chunk_matches.c.note_id),
    ).subquery("obsidian_fts_candidate_notes")
    note_scores = (
        select(ObsidianFileORM.note_id, *_note_score_columns(query, alias_notes))
        .join(candidate_notes, candidate_notes.c.note_id == ObsidianFileORM.note_id)
        .outerjoin(alias_notes, alias_notes.c.note_id == ObsidianFileORM.note_id)
        .where(*file_conditions)
        .cte("obsidian_fts_note_scores")
        .prefix_with("MATERIALIZED")
    )
    rank = _combined_fts_rank(chunk_matches.c.chunk_rank, note_scores)
    ranked_chunks = (
        select(ObsidianChunkORM.id, ObsidianChunkORM.note_id, rank)
        .join(ObsidianFileORM, ObsidianFileORM.note_id == ObsidianChunkORM.note_id)
        .join(note_scores, note_scores.c.note_id == ObsidianChunkORM.note_id)
        .outerjoin(chunk_matches, chunk_matches.c.chunk_id == ObsidianChunkORM.id)
        .where(_chunk_eligible_clause(note_scores, chunk_matches))
        .order_by(rank.desc())
        .limit(bindparam("limit"))
    )
    return ObsidianFtsQuery(statement=ranked_chunks, parameters=parameters)


def build_obsidian_fts_batch_query(
    query_texts: Sequence[str],
    limit: int,
    alexandria_type: AlexandriaNoteType | None = None,
    excluded_alexandria_types: Sequence[AlexandriaNoteType] | None = None,
    excluded_statuses: list[str] | None = None,
    included_statuses: list[str] | None = None,
    excluded_path_prefixes: list[str] | None = None,
    project: str | None = None,
    tags: Sequence[str] | None = None,
    *,
    extra_file_predicate: ColumnElement[bool] | None = None,
    original_query_text: str | None = None,
) -> ObsidianFtsBatchQuery | None:
    """Build a single parameterized PostgreSQL FTS query over ordered variants.

    Args:
        query_texts: Ordered lexical query variants from broad to focused.
        limit: Maximum number of ranked chunk matches for the winning variant.
        alexandria_type: Optional note type filter.
        excluded_alexandria_types: Note types to exclude.
        excluded_statuses: Note statuses to exclude.
        included_statuses: Note statuses to include.
        excluded_path_prefixes: Vault path prefixes to exclude.
        project: Optional project filter.
        tags: Optional required tags.
        extra_file_predicate: Optional additional filter over ``obsidian_files``.
        original_query_text: Optional unreduced user query text for title/alias boost.

    Returns:
        Bound multi-variant PostgreSQL FTS query, or None when no tokens remain.
    """
    deduped: list[tuple[int, str]] = []
    seen: set[str] = set()
    for order, raw_variant in enumerate(query_texts):
        normalized = _normalized_tsquery_text(raw_variant)
        if normalized is not None and normalized not in seen:
            seen.add(normalized)
            deduped.append((order, normalized))
    if not deduped:
        return None
    exact_text = (
        original_query_text
        if original_query_text is not None
        else query_texts[deduped[0][0]]
    )
    parameters: dict[str, ObsidianFtsParameter] = {
        "combined_query": " | ".join(f"({tsq})" for _, tsq in deduped),
        "exact_title": exact_text.strip().lower(),
        "exact_alias": _normalized_alias(exact_text),
        "limit": limit,
        "indexed_status": "indexed",
    }
    file_conditions = _build_file_conditions(
        parameters,
        alexandria_type,
        excluded_alexandria_types,
        excluded_statuses,
        included_statuses,
        excluded_path_prefixes,
        project,
        tags,
        extra_file_predicate,
    )
    combined_tsq = func.to_tsquery(
        literal_column("'simple'"), bindparam("combined_query")
    )
    fts_variants = _variants_cte(deduped, parameters)
    alias_notes = _alias_notes_cte(file_conditions)
    prefiltered_chunks = _prefiltered_chunks_cte(combined_tsq, file_conditions)
    prefiltered_files = _prefiltered_files_cte(combined_tsq, file_conditions)
    winning = _winning_variant_cte(
        fts_variants, alias_notes, prefiltered_files, prefiltered_chunks
    )
    chunk_matches = (
        select(
            prefiltered_chunks.c.chunk_id,
            prefiltered_chunks.c.note_id,
            func.ts_rank_cd(
                prefiltered_chunks.c.search_document, winning.c.ts_query
            ).label("chunk_rank"),
        )
        .select_from(winning)
        .join(
            prefiltered_chunks,
            prefiltered_chunks.c.search_document.op("@@")(winning.c.ts_query),
        )
        .cte("obsidian_fts_chunk_matches")
        .prefix_with("MATERIALIZED")
    )
    candidate_notes = union(
        select(prefiltered_files.c.note_id)
        .select_from(winning)
        .join(
            prefiltered_files,
            prefiltered_files.c.search_document.op("@@")(winning.c.ts_query),
        ),
        select(alias_notes.c.note_id)
        .select_from(winning)
        .join(alias_notes, literal_column("TRUE")),
        select(chunk_matches.c.note_id),
    ).subquery("obsidian_fts_candidate_notes")
    note_scores = (
        select(
            ObsidianFileORM.note_id,
            winning.c.variant_order,
            *_note_score_columns(winning.c.ts_query, alias_notes),
        )
        .select_from(winning)
        .join(candidate_notes, literal_column("TRUE"))
        .join(ObsidianFileORM, ObsidianFileORM.note_id == candidate_notes.c.note_id)
        .outerjoin(alias_notes, alias_notes.c.note_id == ObsidianFileORM.note_id)
        .where(*file_conditions)
        .cte("obsidian_fts_note_scores")
        .prefix_with("MATERIALIZED")
    )
    rank = _combined_fts_rank(chunk_matches.c.chunk_rank, note_scores)
    ranked_chunks = (
        select(
            ObsidianChunkORM.id,
            ObsidianChunkORM.note_id,
            rank,
            note_scores.c.variant_order,
        )
        .join(ObsidianFileORM, ObsidianFileORM.note_id == ObsidianChunkORM.note_id)
        .join(note_scores, note_scores.c.note_id == ObsidianChunkORM.note_id)
        .outerjoin(chunk_matches, chunk_matches.c.chunk_id == ObsidianChunkORM.id)
        .where(_chunk_eligible_clause(note_scores, chunk_matches))
        .order_by(rank.desc())
        .limit(bindparam("limit"))
    )
    return ObsidianFtsBatchQuery(statement=ranked_chunks, parameters=parameters)


def _normalized_tsquery_text(query_text: str) -> str | None:
    """Tokenize one raw query into an AND tsquery, prefix-matching content tokens."""
    tokens = extract_word_tokens(
        query_text.strip(),
        max_tokens=MAX_FTS_TOKEN_COUNT,
        max_token_length=MAX_FTS_TOKEN_LENGTH,
    )
    return (
        " & ".join(
            token if token.lower() in EXACT_MATCH_FTS_TOKENS else f"{token}:*"
            for token in tokens
        )
        if tokens
        else None
    )


def _alias_notes_cte(file_conditions: Sequence[ColumnElement[bool]]) -> CTE:
    """Build the materialized CTE of eligible notes matching ``exact_alias``."""
    return (
        select(ObsidianFileORM.note_id)
        .where(_exact_alias_match(), *file_conditions)
        .cte("obsidian_fts_alias_notes")
        .prefix_with("MATERIALIZED")
    )


def _variants_cte(
    deduped: Sequence[tuple[int, str]],
    parameters: dict[str, ObsidianFtsParameter],
) -> CTE:
    """Build the materialized CTE of bound `(variant_order, ts_query)` rows."""
    config = literal_column("'simple'")
    rows = []
    for idx, (variant_order, normalized_tsquery) in enumerate(deduped):
        parameters[f"variant_order_{idx}"] = variant_order
        parameters[f"variant_query_{idx}"] = normalized_tsquery
        rows.append(
            select(
                sql_cast(bindparam(f"variant_order_{idx}"), Integer).label(
                    "variant_order"
                ),
                func.to_tsquery(config, bindparam(f"variant_query_{idx}")).label(
                    "ts_query"
                ),
            )
        )
    stmt = rows[0] if len(rows) == 1 else union_all(*rows)
    return stmt.cte("obsidian_fts_variants").prefix_with("MATERIALIZED")


def _prefiltered_chunks_cte(
    combined_tsq: ColumnElement[object],
    file_conditions: Sequence[ColumnElement[bool]],
) -> CTE:
    """Prefilter matching chunks via one bound constant GIN bitmap index scan."""
    return (
        select(
            ObsidianChunkORM.id.label("chunk_id"),
            ObsidianChunkORM.note_id.label("note_id"),
            ObsidianChunkORM.search_document.label("search_document"),
        )
        .join(ObsidianFileORM, ObsidianFileORM.note_id == ObsidianChunkORM.note_id)
        .where(
            ObsidianChunkORM.search_document.op("@@")(combined_tsq),
            *file_conditions,
        )
        .cte("obsidian_fts_prefiltered_chunks")
        .prefix_with("MATERIALIZED")
    )


def _prefiltered_files_cte(
    combined_tsq: ColumnElement[object],
    file_conditions: Sequence[ColumnElement[bool]],
) -> CTE:
    """Prefilter matching files with chunks via one bound constant GIN index scan."""
    has_any_chunk = (
        select(literal_column("1"))
        .select_from(ObsidianChunkORM)
        .where(ObsidianChunkORM.note_id == ObsidianFileORM.note_id)
        .correlate(ObsidianFileORM)
        .exists()
    )
    return (
        select(
            ObsidianFileORM.note_id.label("note_id"),
            ObsidianFileORM.search_document.label("search_document"),
        )
        .where(
            ObsidianFileORM.search_document.op("@@")(combined_tsq),
            has_any_chunk,
            *file_conditions,
        )
        .cte("obsidian_fts_prefiltered_files")
        .prefix_with("MATERIALIZED")
    )


def _winning_variant_cte(
    fts_variants: CTE,
    alias_notes: CTE,
    prefiltered_files: CTE,
    prefiltered_chunks: CTE,
) -> CTE:
    """Build the materialized CTE selecting the earliest matching query variant."""
    has_alias = (
        select(literal_column("1"))
        .select_from(alias_notes)
        .join(ObsidianChunkORM, ObsidianChunkORM.note_id == alias_notes.c.note_id)
        .exists()
    )
    has_file = (
        select(literal_column("1"))
        .select_from(prefiltered_files)
        .where(prefiltered_files.c.search_document.op("@@")(fts_variants.c.ts_query))
        .correlate(fts_variants)
        .exists()
    )
    has_chunk = (
        select(literal_column("1"))
        .select_from(prefiltered_chunks)
        .where(prefiltered_chunks.c.search_document.op("@@")(fts_variants.c.ts_query))
        .correlate(fts_variants)
        .exists()
    )
    return (
        select(fts_variants.c.variant_order, fts_variants.c.ts_query)
        .where(or_(has_alias, has_file, has_chunk))
        .order_by(fts_variants.c.variant_order.asc())
        .limit(1)
        .cte("obsidian_fts_winning_variant")
        .prefix_with("MATERIALIZED")
    )


def _note_score_columns(
    ts_query: ColumnElement[object],
    alias_notes: CTE,
) -> tuple[
    ColumnElement[object],
    ColumnElement[float],
    ColumnElement[float],
    ColumnElement[bool],
]:
    """Build note-level rank, title boost, alias boost, and chunk inclusion columns."""
    title_eq = func.lower(func.trim(ObsidianFileORM.title)) == bindparam("exact_title")
    title_boost = case((title_eq, EXACT_TITLE_FTS_RANK_BOOST), else_=0.0).label(
        "title_boost"
    )
    alias_hit = alias_notes.c.note_id.is_not(None)
    alias_boost = case((alias_hit, EXACT_ALIAS_FTS_RANK_BOOST), else_=0.0).label(
        "alias_boost"
    )
    note_rank = (
        func.ts_rank_cd(ObsidianFileORM.search_document, ts_query) * 0.5
    ).label("note_rank")
    include_all = or_(ObsidianFileORM.search_document.op("@@")(ts_query), alias_hit)
    return note_rank, title_boost, alias_boost, include_all.label("include_all_chunks")


def _chunk_eligible_clause(note_scores: CTE, chunk_matches: CTE) -> ColumnElement[bool]:
    """Return the predicate selecting all chunks of matched notes or matched chunks."""
    return or_(
        note_scores.c.include_all_chunks.is_(True),
        chunk_matches.c.chunk_id.is_not(None),
    )


def _combined_fts_rank(
    chunk_rank: ColumnElement[float],
    note_scores: CTE,
) -> ColumnElement[float]:
    """Build the combined chunk, note, title, and alias FTS rank expression."""
    total = (
        func.coalesce(chunk_rank, literal_column("0.0::real"))
        + note_scores.c.note_rank
        + note_scores.c.title_boost
        + note_scores.c.alias_boost
    )
    return cast(ColumnElement[float], total.label("rank"))


def _build_file_conditions(
    parameters: dict[str, ObsidianFtsParameter],
    alexandria_type: AlexandriaNoteType | None,
    excluded_alexandria_types: Sequence[AlexandriaNoteType] | None,
    excluded_statuses: list[str] | None,
    included_statuses: list[str] | None,
    excluded_path_prefixes: list[str] | None,
    project: str | None,
    tags: Sequence[str] | None,
    extra_file_predicate: ColumnElement[bool] | None,
) -> list[ColumnElement[bool]]:
    """Build reusable file-level predicates and bind parameter values."""
    conds: list[ColumnElement[bool]] = [
        ObsidianFileORM.index_status == bindparam("indexed_status")
    ]
    if alexandria_type is not None:
        conds.append(ObsidianFileORM.alexandria_type == bindparam("alexandria_type"))
        parameters["alexandria_type"] = alexandria_type.value
    if excluded_alexandria_types:
        param = bindparam("excluded_alexandria_types", expanding=True)
        conds.append(ObsidianFileORM.alexandria_type.not_in(param))
        parameters["excluded_alexandria_types"] = [
            t.value for t in excluded_alexandria_types
        ]
    if excluded_statuses:
        param = bindparam("excluded_statuses", expanding=True)
        conds.append(func.lower(ObsidianFileORM.status).not_in(param))
        parameters["excluded_statuses"] = [s.strip().lower() for s in excluded_statuses]
    if included_statuses:
        param = bindparam("included_statuses", expanding=True)
        conds.append(ObsidianFileORM.recall_status.in_(param))
        parameters["included_statuses"] = [s.strip().lower() for s in included_statuses]
    if excluded_path_prefixes:
        for index, prefix in enumerate(excluded_path_prefixes):
            name = f"excluded_path_prefix_{index}"
            conds.append(
                ~ObsidianFileORM.relative_path.like(bindparam(name), escape="\\")
            )
            parameters[name] = f"{_escape_like_pattern(prefix)}%"
    if project is not None:
        conds.append(ObsidianFileORM.project == bindparam("project"))
        parameters["project"] = project
    if tags:
        tags_jsonb = sql_cast(ObsidianFileORM.tags, JSONB)
        for index, tag in enumerate(tags):
            name = f"required_tag_{index}"
            conds.append(tags_jsonb.contains(bindparam(name, type_=JSONB)))
            parameters[name] = [tag]
    if extra_file_predicate is not None:
        conds.append(extra_file_predicate)
    return conds


def _escape_like_pattern(value: str) -> str:
    """Escape SQL LIKE wildcards in a literal path prefix."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _exact_alias_match() -> ColumnElement[bool]:
    """Return an indexable exact match over scalar or array alias frontmatter."""
    alias_array = sql_cast(
        pg_array([bindparam("exact_alias", type_=Text)]), ARRAY(Text)
    )
    expr = func.obsidian_normalized_aliases(ObsidianFileORM.frontmatter_json).op("@>")(
        alias_array
    )
    return cast(ColumnElement[bool], expr)


def _normalized_alias(value: str) -> str:
    """Normalize one alias lookup using canonical whitespace and case rules."""
    return " ".join(value.casefold().split())
