"""PostgreSQL full-text helpers for Obsidian vault search."""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import (
    ARRAY,
    CTE,
    Integer,
    Select,
    Text,
    bindparam,
    case,
    func,
    literal_column,
    or_,
    select,
    union,
    union_all,
)
from sqlalchemy.sql.elements import ColumnElement

from app.obsidian.infrastructure.models.obsidian_index_models import (
    ObsidianChunkORM,
    ObsidianFileORM,
)
from app.obsidian.infrastructure.repositories.obsidian_fts_inputs import (
    exact_alias_match,
)

EXACT_TITLE_FTS_RANK_BOOST = 1.0
EXACT_ALIAS_FTS_RANK_BOOST = 1.0

type ObsidianFtsStatement = Select[str, str, float]
type ObsidianFtsBatchStatement = Select[str, str, float, int]


def single_fts_statement(
    file_conditions: Sequence[ColumnElement[bool]],
) -> ObsidianFtsStatement:
    """Rank a single tsquery under the caller's file policy."""
    query = func.to_tsquery(literal_column("'simple'"), bindparam("query"))
    alias_notes = _alias_notes_cte(file_conditions)
    # Gate and score each distinct note once, even when many chunks match.
    chunk = ObsidianChunkORM
    chunk_matches = (
        select(
            chunk.id.label("chunk_id"),
            chunk.note_id,
            chunk.chunk_index,
            func.ts_rank_cd(chunk.search_document, query).label("chunk_rank"),
        )
        .join(ObsidianFileORM, ObsidianFileORM.note_id == chunk.note_id)
        .where(chunk.search_document.op("@@")(query), *file_conditions)
        .cte("obsidian_fts_chunk_matches")
        .prefix_with("MATERIALIZED")
    )
    candidate_notes = union(
        select(ObsidianFileORM.note_id).where(
            ObsidianFileORM.search_document.op("@@")(query)
        ),
        select(alias_notes.c.note_id),
        select(chunk_matches.c.note_id).distinct(),
    ).subquery("obsidian_fts_candidate_notes")
    note_scores = (
        select(ObsidianFileORM.note_id, *_note_score_columns(query, alias_notes))
        .join(candidate_notes, candidate_notes.c.note_id == ObsidianFileORM.note_id)
        .outerjoin(alias_notes, alias_notes.c.note_id == ObsidianFileORM.note_id)
        .where(*file_conditions)
        .cte("obsidian_fts_note_scores")
        .prefix_with("MATERIALIZED")
    )
    return _ranked_chunks(note_scores, chunk_matches)


def variant_fts_statement(
    file_conditions: Sequence[ColumnElement[bool]], multiple: bool
) -> ObsidianFtsBatchStatement:
    """Choose the first successful lexical variant before ranking candidates."""
    if not multiple:
        return single_fts_statement(file_conditions).add_columns(literal_column("0"))
    combined_tsq = func.to_tsquery(
        literal_column("'simple'"), bindparam("combined_query")
    )
    fts_variants = _variants_cte()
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
            prefiltered_chunks.c.chunk_index,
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
        select(chunk_matches.c.note_id).distinct(),
    ).subquery("obsidian_fts_candidate_notes")
    note_scores = (
        select(
            ObsidianFileORM.note_id,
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
    ranked = _ranked_chunks(note_scores, chunk_matches)
    return ranked.add_columns(select(winning.c.variant_order).scalar_subquery())


def _alias_notes_cte(file_conditions: Sequence[ColumnElement[bool]]) -> CTE:
    """Build the materialized CTE of eligible notes matching ``exact_alias``."""
    return (
        select(ObsidianFileORM.note_id)
        .where(exact_alias_match(), *file_conditions)
        .cte("obsidian_fts_alias_notes")
        .prefix_with("MATERIALIZED")
    )


def _variants_cte() -> CTE:
    """Zip original positions and normalized queries without changing SQL per batch size."""
    rows = (
        func.unnest(
            bindparam("variant_orders", type_=ARRAY(Integer, dimensions=1)),
            bindparam("variant_queries", type_=ARRAY(Text, dimensions=1)),
        )
        .table_valued("variant_order", "needle")
        .render_derived()
    )
    return (
        select(
            rows.c.variant_order,
            func.to_tsquery(literal_column("'simple'"), rows.c.needle).label(
                "ts_query"
            ),
        )
        .cte("obsidian_fts_variants")
        .prefix_with("MATERIALIZED")
    )


def _prefiltered_chunks_cte(
    combined_tsq: ColumnElement[object],
    file_conditions: Sequence[ColumnElement[bool]],
) -> CTE:
    """Prefilter matching chunks via one bound constant GIN bitmap index scan."""
    return (
        select(
            ObsidianChunkORM.id.label("chunk_id"),
            ObsidianChunkORM.note_id.label("note_id"),
            ObsidianChunkORM.chunk_index,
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


def _ranked_chunks(note_scores: CTE, chunk_matches: CTE) -> ObsidianFtsStatement:
    """Only a file or alias hit needs chunks outside the GIN matches."""
    chunk = ObsidianChunkORM
    hit = chunk_matches.c
    score = note_scores.c
    hits = select(
        hit.chunk_id.label("id"),
        hit.note_id,
        hit.chunk_index,
        (
            hit.chunk_rank + score.note_rank + score.title_boost + score.alias_boost
        ).label("rank"),
    ).join(note_scores, score.note_id == hit.note_id)
    extras = (
        select(
            chunk.id,
            chunk.note_id,
            chunk.chunk_index,
            score.note_rank + score.title_boost + score.alias_boost,
        )
        .join(note_scores, score.note_id == chunk.note_id)
        .outerjoin(chunk_matches, hit.chunk_id == chunk.id)
        .where(score.include_all_chunks.is_(True), hit.chunk_id.is_(None))
    )
    # Stream disjoint rows into the top-K sort without materializing all siblings.
    candidates = union_all(hits, extras).subquery("obsidian_fts_candidates").c
    return (
        select(candidates.id, candidates.note_id, candidates.rank)
        .order_by(candidates.rank.desc(), candidates.chunk_index, candidates.note_id)
        .limit(bindparam("limit"))
    )
