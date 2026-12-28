"""FTS and vector query store for Obsidian-backed Context recall."""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Sequence
from datetime import datetime
from functools import lru_cache
from itertools import batched, islice
from typing import cast

from pgvector.sqlalchemy import Vector
from sqlalchemy import ARRAY, REAL, Float, Select, bindparam, cast as sql_cast, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.memory.application.retrieval.planning.context_query_planning import (
    is_partial_fts_query,
)
from app.memory.application.retrieval.ranking.vector_scoring import (
    MAX_VECTOR_EVIDENCE_DISTANCE,
    cosine_distance_to_score,
)
from app.memory.domain.contracts.context_recall_contracts import (
    ContextFtsRecall,
    ContextRecallFilter,
    ContextVectorRecall,
)
from app.memory.domain.entities.context_read_models import (
    ContextRecord,
    ContextSearchMatch,
)
from app.memory.infrastructure.repositories.contexts.obsidian.obsidian_context_mapping import (
    chunk_record_from_obsidian_row,
    context_record_from_obsidian_row,
    matches_context_filters,
    obsidian_chunk_metadata_load_only,
    obsidian_file_metadata_load_only,
)
from app.memory.infrastructure.repositories.contexts.search.obsidian_recall_policy import (
    RecallConditions,
    _candidate_limit,
    recall_conditions,
)
from app.obsidian.infrastructure.models.obsidian_index_models import (
    ObsidianChunkORM,
    ObsidianFileORM,
)
from app.obsidian.infrastructure.repositories.obsidian_fts import (
    variant_fts_statement,
)
from app.obsidian.infrastructure.repositories.obsidian_fts_inputs import (
    fts_parameters,
    normalized_alias,
)
from app.shared.infrastructure.postgres_fts_relevance import (
    postgres_fts_rank_to_score,
)
from app.shared.types.extra_types import JSONObject, JSONValue

type RankedObsidianCandidate = tuple[str, str, float]


# SQL shape only. IDs, terms, timestamps and limits are bound by each call.
_rank_statement = lru_cache(maxsize=16)(variant_fts_statement)


@lru_cache(maxsize=16)
def _hydration_statement(
    conditions: RecallConditions,
) -> Select[ObsidianFileORM, ObsidianChunkORM]:
    return (
        select(ObsidianFileORM, ObsidianChunkORM)
        .join(ObsidianChunkORM, ObsidianChunkORM.note_id == ObsidianFileORM.note_id)
        .options(
            obsidian_file_metadata_load_only(), obsidian_chunk_metadata_load_only()
        )
        .where(
            ObsidianChunkORM.id.in_(bindparam("chunk_ids", expanding=True)), *conditions
        )
    )


@lru_cache(maxsize=16)
def _representative_statement(
    conditions: RecallConditions, by_title: bool
) -> Select[ObsidianFileORM, ObsidianChunkORM]:
    predicate = (
        ObsidianFileORM.title == bindparam("selector")
        if by_title
        else ObsidianFileORM.note_id.in_(bindparam("selector", expanding=True))
    )
    chunk = ObsidianChunkORM
    first_id = (
        select(chunk.id)
        .where(chunk.note_id == ObsidianFileORM.note_id, chunk.text.regexp_match(r"\S"))
        .order_by(chunk.chunk_index, chunk.id)
        .limit(1)
        .correlate(ObsidianFileORM)
        .scalar_subquery()
    )
    return (
        select(ObsidianFileORM, chunk)
        .join(chunk, chunk.id == first_id)
        .options(
            obsidian_file_metadata_load_only(), obsidian_chunk_metadata_load_only()
        )
        .where(predicate, *conditions)
        .order_by(ObsidianFileORM.note_id)
        .limit(bindparam("limit"))
    )


async def representative_chunks(
    session: AsyncSession,
    recall_filter: ContextRecallFilter,
    selector: str | tuple[str, ...],
    limit: int,
) -> dict[str, tuple[ObsidianFileORM, ObsidianChunkORM]]:
    """Read one meaningful chunk per eligible title or tuple of graph IDs."""
    statement = _representative_statement(
        recall_conditions(recall_filter), isinstance(selector, str)
    )
    rows = await session.execute(
        statement,
        {**recall_filter.sql_parameters(), "selector": selector, "limit": limit},
    )
    return {note.note_id: (note, chunk) for note, chunk in rows}


@lru_cache(maxsize=16)
def _vector_statement(
    conditions: RecallConditions, dimensions: int, include_candidates: bool
) -> Select[ObsidianFileORM, ObsidianChunkORM, float]:
    distance = cast(
        ColumnElement[float],
        ObsidianChunkORM.embedding.op("<=>", return_type=Float)(
            sql_cast(
                bindparam("query_embedding", type_=ARRAY(REAL, dimensions=1)),
                Vector(dimensions),
            )
        ).label("distance"),
    )
    ranked = (
        select(
            ObsidianChunkORM.id,
            ObsidianChunkORM.note_id,
            distance,
        )
        .join(ObsidianFileORM, ObsidianFileORM.note_id == ObsidianChunkORM.note_id)
        .where(
            ObsidianChunkORM.embedding.is_not(None),
            ObsidianChunkORM.embedding_fingerprint_key == bindparam("fingerprint_key"),
            *conditions,
        )
        .order_by(distance.asc())
        .limit(bindparam("limit"))
        .cte("nearest_chunks")
        .prefix_with("MATERIALIZED")
    )
    # Apply the floor after HNSW's bounded scan. Load only accepted note/chunk pairs.
    statement = (
        select(ObsidianFileORM, ObsidianChunkORM, ranked.c.distance)
        .select_from(ranked)
        .join(ObsidianChunkORM, ObsidianChunkORM.id == ranked.c.id)
        .join(ObsidianFileORM, ObsidianFileORM.note_id == ranked.c.note_id)
        .options(
            obsidian_file_metadata_load_only(), obsidian_chunk_metadata_load_only()
        )
        # PostgreSQL 17 otherwise trusts relaxed HNSW order across the CTE.
        .order_by(ranked.c.distance + 0)
    )
    if not include_candidates:
        statement = statement.where(ranked.c.distance <= MAX_VECTOR_EVIDENCE_DISTANCE)
    return statement


class ObsidianContextQueryStore:
    """Execute Obsidian-backed Context FTS and vector queries."""

    def __init__(self, session: AsyncSession) -> None:
        """Initialize the shared async database session."""
        self._session = session

    async def search_fts(self, recall: ContextFtsRecall) -> list[ContextSearchMatch]:
        """Search indexed Obsidian note chunks through PostgreSQL FTS."""
        recall_filter = recall.recall_filter
        if recall.title_only:
            title_limit = _candidate_limit(recall_filter.limit) + 1
            rows = await representative_chunks(
                session=self._session,
                recall_filter=recall_filter,
                selector=recall.query,
                limit=title_limit,
            )
            matches: list[ContextSearchMatch] = []
            for note, chunk in rows.values():
                context = context_record_from_obsidian_row(
                    note, fallback_summary=chunk.text
                )
                if matches_context_filters(note, context, recall_filter):
                    matches.append(
                        ContextSearchMatch(
                            context=context,
                            chunk=chunk_record_from_obsidian_row(
                                chunk, title=note.title
                            ),
                            # A truncated candidate set cannot establish title uniqueness.
                            score=1.0 if len(rows) < title_limit else 0.0,
                            fts_score=None,
                            vector_score=None,
                            graph_score=None,
                            why_retrieved="Exact indexed title.",
                            title_match=True,
                        )
                    )
            return matches

        conditions = recall_conditions(recall_filter)
        remaining = recall.queries or (recall.query,)
        original = recall.original_query or recall.query
        while remaining:
            parameters = fts_parameters(
                remaining, recall.original_query, _candidate_limit(recall_filter.limit)
            )
            if parameters is None:
                return []
            rows = (
                await self._session.execute(
                    _rank_statement(conditions, len(remaining) > 1),
                    {**parameters, **recall_filter.sql_parameters()},
                )
            ).all()
            if not rows:
                return []
            variant = rows[0][3]
            matches = await self._hydrate_fts_matches(
                ranked=[(row[0], row[1], row[2]) for row in rows],
                recall_filter=recall_filter,
                provenance_query=original,
                partial_fts=is_partial_fts_query(original, remaining[variant]),
            )
            if matches:
                return matches
            remaining = remaining[variant + 1 :]
        return []

    async def search_vector(
        self, recall: ContextVectorRecall
    ) -> list[ContextSearchMatch]:
        """Search indexed Obsidian note chunks through pgvector."""
        recall_filter = recall.recall_filter
        parameters: dict[str, str | int | datetime | tuple[float, ...]] = {
            **recall_filter.sql_parameters(),
            "query_embedding": recall.query_embedding,
            "fingerprint_key": recall.fingerprint_key,
            # The Rust lane budget already accounts for vector over-fetch except for kind.
            "limit": recall_filter.limit
            if recall_filter.kind is None
            else _candidate_limit(recall_filter.limit),
        }
        statement = _vector_statement(
            recall_conditions(recall_filter),
            recall.dimensions,
            recall_filter.include_vector_candidates,
        )
        rows = await self._session.execute(statement, parameters)
        matches = _matches(rows=rows, recall_filter=recall_filter, contexts={})
        return list(islice(matches, recall_filter.limit))

    async def _hydrate_fts_matches(
        self,
        ranked: Sequence[RankedObsidianCandidate],
        recall_filter: ContextRecallFilter,
        provenance_query: str,
        partial_fts: bool,
    ) -> list[ContextSearchMatch]:
        """Fetch each bounded batch in one snapshot, retaining its original lane order."""
        matches: list[ContextSearchMatch] = []
        contexts: dict[str, ContextRecord] = {}
        statement = _hydration_statement(recall_conditions(recall_filter))
        params = recall_filter.sql_parameters()
        for batch in batched(ranked, recall_filter.limit, strict=False):
            rows = await self._session.execute(
                statement, {**params, "chunk_ids": [row[0] for row in batch]}
            )
            by_chunk = {chunk.id: (note, chunk) for note, chunk in rows}
            ordered = (
                (pair[0], pair[1], raw_score)
                for chunk_id, note_id, raw_score in batch
                if (pair := by_chunk.get(chunk_id)) is not None
                and pair[0].note_id == note_id
            )
            hydrated = _matches(
                rows=ordered,
                recall_filter=recall_filter,
                contexts=contexts,
                provenance_query=provenance_query,
                partial_fts=partial_fts,
            )
            matches.extend(islice(hydrated, recall_filter.limit - len(matches)))
            if len(matches) == recall_filter.limit:
                break
        return matches


def _matches(
    rows: Iterable[tuple[ObsidianFileORM, ObsidianChunkORM, float]],
    recall_filter: ContextRecallFilter,
    contexts: dict[str, ContextRecord],
    provenance_query: str | None = None,
    partial_fts: bool = False,
) -> Iterator[ContextSearchMatch]:
    """Apply domain checks to bounded rows in rank order, sharing each mapped note."""
    for note, chunk, raw_score in rows:
        if not chunk.text.strip():
            continue
        context = contexts.get(note.note_id)
        if context is None:
            context = context_record_from_obsidian_row(
                note, fallback_summary=chunk.text
            )
            contexts[note.note_id] = context
        if not matches_context_filters(note, context, recall_filter):
            continue
        partial = False
        if provenance_query is None:
            score = cosine_distance_to_score(raw_score)
            reason = "Matched Obsidian vault note chunk with pgvector semantic embedding distance."
        else:
            score = postgres_fts_rank_to_score(raw_score)
            if _matches_alias(note.frontmatter_json, provenance_query):
                reason = (
                    "Matched declared Obsidian alias with PostgreSQL full-text search."
                )
            elif partial_fts:
                reason = "Matched only a shorter full-text query. Verify the source."
                partial = True
            else:
                reason = "Matched Obsidian vault note chunk with PostgreSQL full-text search."
        yield ContextSearchMatch(
            chunk=chunk_record_from_obsidian_row(chunk, title=note.title),
            graph_score=None,
            partial_fts=partial,
            context=context,
            score=score,
            fts_score=score if provenance_query is not None else None,
            vector_score=score if provenance_query is None else None,
            why_retrieved=reason,
        )


def _matches_alias(frontmatter: JSONObject, query: str) -> bool:
    """Check the original query against declared aliases."""
    normalized_query = normalized_alias(query)
    for field_name in ("aliases", "report_aliases"):
        value: JSONValue | None = frontmatter.get(field_name)
        values = (
            [value]
            if isinstance(value, str)
            else value
            if isinstance(value, list)
            else []
        )
        if any(
            isinstance(item, str) and normalized_alias(item) == normalized_query
            for item in values
        ):
            return True
    return False
