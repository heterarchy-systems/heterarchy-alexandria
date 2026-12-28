"""FTS and vector query store for Obsidian-backed Context recall."""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Sequence
from itertools import batched, islice
from typing import cast

from pgvector.sqlalchemy import Vector
from sqlalchemy import ARRAY, REAL, Float, and_, bindparam, cast as sql_cast, select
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
from app.memory.domain.event_enum.context_enums import (
    ContextRecallLifecycleStatus,
)
from app.memory.infrastructure.repositories.contexts.obsidian.obsidian_context_mapping import (
    DEFAULT_EXCLUDED_OBSIDIAN_RECALL_PREFIXES,
    chunk_record_from_obsidian_row,
    context_record_from_obsidian_row,
    matches_context_filters,
    obsidian_chunk_metadata_load_only,
    obsidian_file_metadata_load_only,
)
from app.memory.infrastructure.repositories.contexts.search.obsidian_recall_policy import (
    _candidate_limit,
    _recall_visibility_conditions,
    obsidian_scope_recall_clause,
    recall_note_clause,
)
from app.obsidian.infrastructure.models.obsidian_index_models import (
    ObsidianChunkORM,
    ObsidianFileORM,
)
from app.obsidian.infrastructure.repositories.obsidian_fts import (
    build_obsidian_fts_batch_query,
    build_obsidian_fts_query,
)
from app.obsidian.infrastructure.repositories.obsidian_fts_inputs import (
    normalized_alias,
)
from app.shared.infrastructure.postgres_fts_relevance import (
    postgres_fts_rank_to_score,
)
from app.shared.types.extra_types import JSONObject, JSONValue

type RankedObsidianCandidate = tuple[str, str, float]


async def representative_chunks(
    session: AsyncSession,
    recall_filter: ContextRecallFilter,
    predicate: ColumnElement[bool],
    limit: int,
) -> dict[str, tuple[ObsidianFileORM, ObsidianChunkORM]]:
    """Read one meaningful chunk per eligible title or graph candidate."""
    scope = recall_filter.scope_identity
    chunk = ObsidianChunkORM
    first_id = (
        select(chunk.id)
        .where(chunk.note_id == ObsidianFileORM.note_id, chunk.text.regexp_match(r"\S"))
        .order_by(chunk.chunk_index, chunk.id)
        .limit(1)
        .correlate(ObsidianFileORM)
        .scalar_subquery()
    )
    statement = (
        select(ObsidianFileORM, chunk)
        .join(chunk, chunk.id == first_id)
        .options(
            obsidian_file_metadata_load_only(), obsidian_chunk_metadata_load_only()
        )
        .where(
            predicate,
            *_recall_visibility_conditions(recall_filter.lifecycle_statuses),
            obsidian_scope_recall_clause(scope),
            recall_note_clause(recall_filter),
        )
        .order_by(ObsidianFileORM.note_id)
        .limit(limit)
    )
    rows = await session.execute(statement, scope.sql_parameters())
    return {note.note_id: (note, chunk) for note, chunk in rows}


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
                predicate=ObsidianFileORM.title == recall.query,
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

        scope_filter = recall_filter.scope_identity
        scope_predicate = and_(
            obsidian_scope_recall_clause(scope_filter),
            recall_note_clause(recall_filter),
        )
        included_statuses = list(
            ContextRecallLifecycleStatus.obsidian_values(
                recall_filter.lifecycle_statuses
            )
        )
        excluded_prefixes = list(DEFAULT_EXCLUDED_OBSIDIAN_RECALL_PREFIXES)
        candidate_limit = _candidate_limit(recall_filter.limit)
        active_queries = recall.queries or (recall.query,)
        start_index = 0
        while start_index < len(active_queries):
            remaining_queries = active_queries[start_index:]
            if len(remaining_queries) == 1:
                matched_query = remaining_queries[0]
                fts_query = build_obsidian_fts_query(
                    matched_query,
                    limit=candidate_limit,
                    included_statuses=included_statuses,
                    excluded_path_prefixes=excluded_prefixes,
                    project=None,
                    extra_file_predicate=scope_predicate,
                    original_query_text=recall.original_query,
                    alexandria_type=None,
                    excluded_alexandria_types=None,
                    tags=None,
                )
                if fts_query is None:
                    return []
                parameters = dict(fts_query.parameters)
                parameters.update(scope_filter.sql_parameters())
                rows = await self._session.execute(fts_query.statement, parameters)
                ranked = [(row[0], row[1], row[2]) for row in rows.all()]
                rel_variant_order = 0
            else:
                batch_query = build_obsidian_fts_batch_query(
                    remaining_queries,
                    limit=candidate_limit,
                    included_statuses=included_statuses,
                    excluded_path_prefixes=excluded_prefixes,
                    extra_file_predicate=scope_predicate,
                    original_query_text=recall.original_query,
                )
                if batch_query is None:
                    return []
                parameters = dict(batch_query.parameters)
                parameters.update(scope_filter.sql_parameters())
                batch_rows = (
                    await self._session.execute(batch_query.statement, parameters)
                ).all()
                if not batch_rows:
                    return []
                rel_variant_order = batch_rows[0][3]
                matched_query = remaining_queries[rel_variant_order]
                ranked = [(row[0], row[1], row[2]) for row in batch_rows]
            matches = await self._hydrate_fts_matches(
                ranked=ranked,
                recall_filter=recall_filter,
                provenance_query=recall.original_query or recall.query,
                partial_fts=is_partial_fts_query(
                    recall.original_query or recall.query, matched_query
                ),
            )
            if matches:
                return matches
            start_index += rel_variant_order + 1
        return []

    async def search_vector(
        self, recall: ContextVectorRecall
    ) -> list[ContextSearchMatch]:
        """Search indexed Obsidian note chunks through pgvector."""
        recall_filter = recall.recall_filter
        scope_filter = recall_filter.scope_identity
        distance = cast(
            ColumnElement[float],
            ObsidianChunkORM.embedding.op("<=>", return_type=Float)(
                sql_cast(
                    bindparam("query_embedding", type_=ARRAY(REAL, dimensions=1)),
                    Vector(recall.dimensions),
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
                ObsidianChunkORM.embedding_fingerprint_key
                == bindparam("fingerprint_key"),
                *_recall_visibility_conditions(recall_filter.lifecycle_statuses),
                recall_note_clause(recall_filter),
                obsidian_scope_recall_clause(scope_filter),
            )
            .order_by(distance.asc())
            .limit(bindparam("limit"))
            .cte("nearest_chunks")
            .prefix_with("MATERIALIZED")
        )
        parameters: dict[str, str | int | tuple[float, ...]] = {
            **scope_filter.sql_parameters(),
            "query_embedding": recall.query_embedding,
            "fingerprint_key": recall.fingerprint_key,
            # The Rust lane budget already accounts for vector over-fetch except for kind.
            "limit": recall_filter.limit
            if recall_filter.kind is None
            else _candidate_limit(recall_filter.limit),
        }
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
        if not recall_filter.include_vector_candidates:
            statement = statement.where(
                ranked.c.distance <= MAX_VECTOR_EVIDENCE_DISTANCE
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
        scope = recall_filter.scope_identity
        for batch in batched(ranked, recall_filter.limit, strict=False):
            statement = (
                select(ObsidianFileORM, ObsidianChunkORM)
                .join(
                    ObsidianChunkORM,
                    ObsidianChunkORM.note_id == ObsidianFileORM.note_id,
                )
                .options(
                    obsidian_file_metadata_load_only(),
                    obsidian_chunk_metadata_load_only(),
                )
                .where(
                    ObsidianChunkORM.id.in_([chunk_id for chunk_id, _, _ in batch]),
                    *_recall_visibility_conditions(recall_filter.lifecycle_statuses),
                    obsidian_scope_recall_clause(scope),
                    recall_note_clause(recall_filter),
                )
            )
            rows = await self._session.execute(statement, scope.sql_parameters())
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
