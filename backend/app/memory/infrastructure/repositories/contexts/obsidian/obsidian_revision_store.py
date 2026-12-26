"""PostgreSQL access to displaced, dated Context versions under live ownership."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import cast, func, literal_column, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession

from app.memory.domain.contracts.context_recall_contracts import ScopeIdentity
from app.memory.domain.contracts.temporal_recall_contracts import (
    MemoryTemporalRecallRequest,
)
from app.memory.domain.event_enum.context_enums import (
    ContextRecallLifecycleStatus,
    ContextScope,
    RagStrategy,
)
from app.memory.infrastructure.repositories.contexts.search.obsidian_recall_policy import (
    _recall_visibility_conditions,
    obsidian_scope_recall_clause,
)
from app.obsidian.application.notes.reading.obsidian_note_reader import (
    ObsidianNoteReader,
)
from app.obsidian.domain.entities.obsidian_note import ObsidianNote
from app.obsidian.infrastructure.models.obsidian_index_models import (
    ObsidianContextRevisionORM,
    ObsidianFileORM,
)
from app.obsidian.infrastructure.repositories.obsidian_fts_inputs import (
    normalized_tsquery_text,
)
from app.obsidian.infrastructure.repositories.obsidian_index_mapping import (
    CONTEXT_REVISION,
)
from app.shared.infrastructure.postgres_fts_relevance import postgres_fts_rank_to_score


def _restore(snapshot: str, live: ObsidianNote) -> ObsidianNote | None:
    prior = CONTEXT_REVISION.validate_json(snapshot, strict=True)
    if (
        prior.note_id != live.note_id
        or prior.project != live.project
        or not prior.retains_history()
        or not prior.is_shared_source(live.project)
        or not live.retains_history()
    ):
        return None
    return prior


class ObsidianRevisionStore:
    """Retained copies never authorize a read after removal or a scope change."""

    def __init__(self, session: AsyncSession, reader: ObsidianNoteReader) -> None:
        self._session = session
        self._reader = reader

    async def at(self, note: ObsidianNote, cutoff: datetime) -> ObsidianNote | None:
        """Return the observed edition or leave time checks to the normal live path."""
        if (
            not note.retains_history()
            or note.revision_seen_at is None
            or note.revision_seen_at <= cutoff
        ):
            return note
        rev = ObsidianContextRevisionORM
        snapshot = (
            await self._session.scalars(
                select(rev.snapshot).where(
                    rev.note_id == note.note_id,
                    rev.seen_at <= cutoff,
                    rev.replaced_at > cutoff,
                )
            )
        ).one_or_none()
        return _restore(snapshot, live=note) if snapshot is not None else None

    async def search(
        self, request: MemoryTemporalRecallRequest
    ) -> tuple[tuple[ObsidianNote, float], ...]:
        """Search displaced titles and lexical evidence inside the known-at interval."""
        cutoff = request.known_at
        if (
            cutoff is None
            or request.strategy is RagStrategy.VECTOR_ONLY
            or request.workspace_id is not None
        ):
            return ()
        scopes = tuple(
            s
            for s in request.include_scopes
            if s in (ContextScope.GLOBAL, ContextScope.PROJECT)
        )
        if not scopes:
            return ()
        scope = ScopeIdentity(
            include_scopes=scopes,
            project=request.project,
            workspace_id=None,
            agent_id=None,
            user_id=None,
            session_id=None,
        )
        rev = ObsidianContextRevisionORM
        live = ObsidianFileORM
        data = cast(rev.snapshot, JSONB)
        front = data["frontmatter"]
        title = data["title"].astext
        query = request.query.strip()
        simple = literal_column("'simple'")
        needle = normalized_tsquery_text(query)
        if request.strategy is RagStrategy.TITLE_ONLY:
            predicate = title == query
            score = literal_column("1.0::real")
        else:
            if not needle:
                return ()
            terms = func.to_tsquery(simple, needle)
            document = func.to_tsvector(simple, title + " " + data["body"].astext)
            predicate = document.op("@@")(terms)
            score = func.ts_rank_cd(document, terms)
        statement = (
            select(rev.note_id, rev.snapshot, score.label("rank"), live.source_hash)
            .join(live, live.note_id == rev.note_id)
            .where(
                rev.seen_at <= cutoff,
                rev.replaced_at > cutoff,
                predicate,
                *_recall_visibility_conditions(request.include_lifecycle_statuses),
                obsidian_scope_recall_clause(scope),
                data["project"].astext.is_not_distinct_from(live.project),
                data["status"].astext.in_(
                    ContextRecallLifecycleStatus.obsidian_values(
                        request.include_lifecycle_statuses
                    )
                ),
            )
            .order_by(score.desc(), rev.note_id)
            .limit(
                request.limit + 1
                if request.strategy is RagStrategy.TITLE_ONLY
                else request.limit
            )
        )
        if request.report_period is not None:
            key = "week" if "-W" in request.report_period else "date"
            statement = statement.where(front[key].astext == request.report_period)
        if request.entity is not None:
            entity = front["entity"]
            statement = statement.where(
                func.jsonb_typeof(entity) == "string",
                func.btrim(entity.astext) == request.entity,
            )
        if request.kind is not None:
            statement = statement.where(
                front["context_kind"].astext == request.kind.value
            )
        rows = (await self._session.execute(statement, scope.sql_parameters())).all()
        sources = await self._reader.verified_indexed_sources(
            tuple(row[0] for row in rows)
        )
        results: list[tuple[ObsidianNote, float]] = []
        for note_id, snapshot, rank, digest in rows:
            current = sources.get(note_id)
            if current is None or current.source_hash != digest:
                continue
            prior = _restore(snapshot, live=current)
            if prior is not None:
                results.append((prior, postgres_fts_rank_to_score(rank)))
        return tuple(results)
