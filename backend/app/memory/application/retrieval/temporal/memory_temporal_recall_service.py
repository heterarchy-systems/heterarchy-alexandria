"""Canonical frontmatter-authoritative current and historical Context recall."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import datetime
from itertools import islice

import anyio
from pydantic import TypeAdapter, ValidationError

from app.memory.application.contexts.records.context_service_ports import (
    ContextTemporalSearchPort,
)
from app.memory.application.retrieval.obsidian_exact_selector_resolver import (
    retained_source_match,
)
from app.memory.application.retrieval.planning.context_query_planning import (
    is_partial_fts_query,
)
from app.memory.application.retrieval.temporal.memory_temporal_recall_policy import (
    include_temporal_match,
    revision_known_at,
    state_is_current,
)
from app.memory.domain.contracts.temporal_recall_contracts import (
    MemoryTemporalRecallRequest,
)
from app.memory.domain.entities.context_read_models import (
    ContextPack,
    ContextRecord,
    ContextSearchMatch,
)
from app.memory.domain.entities.temporal_recall_entities import (
    MemoryTemporalRecallMatch,
    MemoryTemporalRecallPack,
    MemoryTemporalState,
)
from app.memory.domain.event_enum.context_enums import RagStrategy
from app.memory.domain.event_enum.temporal_recall_enums import MemoryTemporalRecallMode
from app.memory.domain.repositories.contexts.context_retrieval_kernel_provider import (
    IContextRetrievalKernelProvider,
)
from app.memory.domain.types.context_payload_types import ContextMetadataPayload
from app.obsidian.application.notes.reading.obsidian_note_reader import (
    ObsidianNoteReader,
)
from app.obsidian.domain.entities.obsidian_note import ObsidianNote
from app.shared.exceptions.memory_context_exceptions import MemoryContextValidationError
from app.shared.schemas.datetime_schemas import AwareTimestamp
from app.shared.types.extra_types import JSONValue
from app.shared.types.types_convert_utils import now_utc

AMBIGUOUS_TITLE = "AMBIGUOUS_TITLE: select a project, date, or note ID."
_AWARE_TIMESTAMP_ADAPTER = TypeAdapter(AwareTimestamp)


class MemoryTemporalRecallService:
    """Apply canonical frontmatter temporal state to ranked Context search results."""

    def __init__(
        self,
        context_service: ContextTemporalSearchPort,
        note_reader: ObsidianNoteReader | None = None,
        kernel: IContextRetrievalKernelProvider | None = None,
        search_revisions: Callable[
            [MemoryTemporalRecallRequest],
            Awaitable[tuple[tuple[ObsidianNote, float], ...]],
        ]
        | None = None,
    ) -> None:
        self._context_service = context_service
        self._note_reader = note_reader
        self._kernel = kernel
        self._search_revisions = search_revisions

    async def recall(
        self,
        request: MemoryTemporalRecallRequest,
    ) -> MemoryTemporalRecallPack:
        """Return ranked Context matches visible from one temporal perspective."""
        query = request.query.strip()
        _validate_request(query, request.limit)
        search_limit = (
            request.limit
            if request.mode is MemoryTemporalRecallMode.ALL
            else temporal_candidate_limit(request.limit)
        )
        pack = await self._context_service.search(
            query=query,
            strategy=request.strategy,
            limit=search_limit,
            project=request.project,
            kind=request.kind,
            include_scopes=(
                list(request.include_scopes) if request.include_scopes else None
            ),
            workspace_id=request.workspace_id,
            agent_id=request.agent_id,
            user_id=request.user_id,
            session_id=request.session_id,
            include_lifecycle_statuses=(
                list(request.include_lifecycle_statuses)
                if request.include_lifecycle_statuses
                else None
            ),
            prefer_memory_functions=None,
            created_after=None,
            created_before=None,
            report_period=request.report_period,
            entity=request.entity,
            include_vector_candidates=request.strategy is RagStrategy.VECTOR_ONLY,
            known_at=request.known_at,
        )
        titles = pack.effective_strategy is RagStrategy.TITLE_ONLY
        truncated = pack.title_candidates_truncated
        expanded = replace(request, limit=search_limit)
        if request.known_at is None and not titles:
            return await self.apply_view(pack, request)
        view = await self.apply_view(pack, expanded)
        if request.known_at is None:
            return _resolve_titles(view, request.limit, truncated)
        if (
            self._note_reader is None
            or self._search_revisions is None
            or self._kernel is None
        ):
            raise MemoryContextValidationError("known_at requires source verification")
        # The index can outlive the Markdown, or change between search and readback.
        ids = tuple(
            dict.fromkeys(
                item.match.context.id.removeprefix("obsidian:") for item in view.matches
            )
        )
        sources = await self._note_reader.verified_indexed_sources(ids)
        verified = tuple(
            item
            for item in view.matches
            if (note := sources.get(item.match.context.id.removeprefix("obsidian:")))
            is not None
            and note.source_hash
            == item.match.context.context_metadata.get("revision_source_hash")
        )
        warnings = view.warnings
        if len(verified) != len(view.matches):
            warnings = (*warnings, "Historical source unavailable or changed.")
        if request.strategy is not RagStrategy.VECTOR_ONLY:
            editions = await self._search_revisions(expanded)
            if editions:
                truncated |= len(editions) > search_limit
                prior = await anyio.to_thread.run_sync(
                    _revision_matches, editions, titles, query
                )
                historical = await self.apply_view(
                    replace(pack, matches=prior, warnings=()), expanded
                )
                warnings = tuple(dict.fromkeys((*warnings, *historical.warnings)))
                if historical.matches:
                    verified = _rank_editions(
                        current=verified,
                        prior=historical.matches,
                        strategy=pack.effective_strategy,
                        kernel=self._kernel,
                        limit=request.limit,
                    )
        else:
            warnings = (
                *warnings,
                "Retained editions have no historical vectors. Use exact or lexical recall for them.",
            )
        if titles:
            return _resolve_titles(
                replace(view, matches=verified, warnings=warnings),
                request.limit,
                truncated,
            )
        return replace(view, matches=verified[: request.limit], warnings=warnings)

    async def apply_view(
        self,
        pack: ContextPack,
        request: MemoryTemporalRecallRequest,
    ) -> MemoryTemporalRecallPack:
        """Apply current, historical, or all-state policy to an existing pack.

        Canonical Obsidian frontmatter is the single authority for temporal
        validity and supersede state.
        """
        query = request.query.strip()
        _validate_request(query, request.limit)
        now = now_utc()
        as_of = _resolved_as_of(request, now=now)
        matches: list[MemoryTemporalRecallMatch] = []
        warnings = list(pack.warnings)
        for match in pack.matches:
            state = temporal_state_from_context_metadata(match.context, now=now)
            if request.known_at is not None and not revision_known_at(
                state=state,
                context=match.context,
                cutoff=request.known_at,
                seen_at=_metadata_timestamp(
                    match.context.context_metadata, "revision_seen_at"
                ),
            ):
                warnings.append(
                    "Historical revision excluded: only dated Context notes with verified local receipt qualify."
                )
                continue
            if not include_temporal_match(
                mode=request.mode,
                state=state,
                context=match.context,
                as_of=as_of,
                now=now,
            ):
                continue
            matches.append(
                MemoryTemporalRecallMatch(
                    match=match,
                    is_current=match.context.context_metadata.get("authority")
                    != "HISTORICAL"
                    and state_is_current(
                        state=state,
                        context=match.context,
                        now=now,
                    ),
                    superseded_by=() if state is None else state.superseded_by,
                    supersedes=() if state is None else state.supersedes,
                    relation_summary=() if state is None else state.relation_summary,
                )
            )
            if len(matches) >= request.limit:
                break
        return MemoryTemporalRecallPack(
            query=query,
            mode=request.mode,
            as_of=(
                as_of
                if request.mode is MemoryTemporalRecallMode.HISTORICAL
                else request.as_of
            ),
            strategy=pack.strategy,
            effective_strategy=pack.effective_strategy,
            warnings=tuple(dict.fromkeys(warnings)),
            recall_scopes=tuple(pack.recall_scopes),
            matches=tuple(matches),
        )


def _resolve_titles(
    view: MemoryTemporalRecallPack,
    limit: int,
    truncated: bool,
) -> MemoryTemporalRecallPack:
    """Decide title uniqueness after time and source checks, before the response cap."""
    warnings = tuple(w for w in view.warnings if w != AMBIGUOUS_TITLE)
    ambiguous = truncated or len(view.matches) > 1
    if ambiguous:
        warnings = (*warnings, AMBIGUOUS_TITLE)
    return replace(
        view,
        warnings=warnings,
        matches=tuple(
            replace(item, match=replace(item.match, score=0.0 if ambiguous else 1.0))
            for item in view.matches[:limit]
        ),
    )


def _rank_editions(
    current: tuple[MemoryTemporalRecallMatch, ...],
    prior: tuple[MemoryTemporalRecallMatch, ...],
    strategy: RagStrategy,
    kernel: IContextRetrievalKernelProvider,
    limit: int,
) -> tuple[MemoryTemporalRecallMatch, ...]:
    """Combine time-eligible lexical hits before the final cap, preserving Rust ranking."""
    candidates = {item.match.context.id: item for item in (*prior, *current)}
    lexical = [
        replace(item.match, score=item.match.fts_score)
        for item in candidates.values()
        if item.match.fts_score is not None
    ]
    if strategy is RagStrategy.TITLE_ONLY:
        return tuple(candidates.values())
    ranked = kernel.rank_best(matches=lexical, limit=limit)
    if strategy is RagStrategy.HYBRID:
        vectors = [
            replace(item.match, score=item.match.vector_score)
            for item in current
            if item.match.vector_score is not None
        ]
        ranked = kernel.merge(
            fts_matches=ranked,
            vector_matches=kernel.rank_best(matches=vectors, limit=limit),
            limit=limit,
        )
    return tuple(replace(candidates[match.context.id], match=match) for match in ranked)


def _revision_matches(
    editions: tuple[tuple[ObsidianNote, float], ...], titles: bool, query: str
) -> tuple[ContextSearchMatch, ...]:
    """Hydrate retained text off-loop without borrowing the current note's chunk or embedding."""
    partial = not titles and is_partial_fts_query(query, query)
    return tuple(
        replace(
            retained_source_match(note),
            partial_fts=partial,
            score=1.0 if titles else score,
            title_match=titles,
            fts_score=None if titles else score,
        )
        for note, score in editions
    )


def temporal_candidate_limit(limit: int) -> int:
    """Bound backfill for candidates rejected by source or time checks."""
    return min(max(limit, 1) * 3, 100)


def current_matches(pack: ContextPack, limit: int) -> list[ContextSearchMatch]:
    """Apply CURRENT once per candidate without building historical response metadata."""
    _validate_request(pack.query.strip(), limit)
    now = now_utc()
    current = (
        item for item in pack.matches if context_is_current(item.context, now=now)
    )
    return list(islice(current, limit))


def context_is_current(context: ContextRecord, *, now: datetime | None = None) -> bool:
    """Admit a current title or graph node through the same temporal policy."""
    now = now or now_utc()
    return state_is_current(
        state=temporal_state_from_context_metadata(context, now=now),
        context=context,
        now=now,
    )


def temporal_state_from_context_metadata(
    context: ContextRecord,
    *,
    now: datetime,
) -> MemoryTemporalState | None:
    """Restore temporal state from canonical Context frontmatter metadata.

    Legacy ``conflict_set_ids`` frontmatter keys on existing Vault notes are
    ignored for backward compatibility without requiring Vault rewrites.

    Args:
        now: Evaluation instant deciding whether ``valid_to`` still lies ahead.

    Returns:
        Restored temporal state, or None when no temporal frontmatter is set.
    """
    metadata = context.context_metadata
    recorded_at = _metadata_timestamp(metadata, "recorded_at")
    observed_at = _metadata_timestamp(metadata, "observed_at")
    available_at = _metadata_timestamp(metadata, "available_at")
    valid_from = _metadata_timestamp(metadata, "valid_from")
    valid_to = _metadata_timestamp(metadata, "valid_to")
    superseded_by = _single_metadata_id(metadata, "superseded_by_context_id")
    supersedes = _single_metadata_id(metadata, "supersedes_context_id")
    relation_summary = _metadata_relation_summary(metadata)
    has_overlay = any(
        (
            recorded_at,
            observed_at,
            available_at,
            valid_from,
            valid_to,
            superseded_by,
            supersedes,
            relation_summary,
        )
    )
    if not has_overlay:
        return None
    return MemoryTemporalState(
        context_id=context.id,
        recorded_at=recorded_at or context.created_at,
        observed_at=observed_at,
        available_at=available_at,
        valid_from=valid_from,
        valid_to=valid_to,
        is_current=(
            not context.is_archived
            and (available_at is None or available_at <= now)
            and (valid_from is None or valid_from <= now)
            and (valid_to is None or valid_to > now)
            and not superseded_by
        ),
        superseded_by=superseded_by,
        supersedes=supersedes,
        relation_summary=relation_summary,
    )


def _validate_request(query: str, limit: int) -> None:
    """Validate shared temporal request bounds for search and apply-view calls."""
    if not query:
        raise MemoryContextValidationError("temporal recall query is required")
    if limit < 1 or limit > 100:
        raise MemoryContextValidationError(
            "temporal recall limit must be between 1 and 100"
        )


def _resolved_as_of(
    request: MemoryTemporalRecallRequest,
    now: datetime,
) -> datetime:
    """Resolve and validate the effective evaluation timestamp."""
    if request.mode is MemoryTemporalRecallMode.HISTORICAL and request.as_of is None:
        raise MemoryContextValidationError(
            "historical temporal recall requires an explicit as_of timestamp"
        )
    if request.known_at is not None and (
        request.mode is not MemoryTemporalRecallMode.HISTORICAL
        or request.known_at.utcoffset() is None
        or request.known_at > now
    ):
        raise MemoryContextValidationError(
            "known_at requires a historical request and an aware, non-future cutoff"
        )
    value = request.as_of or now
    if value.tzinfo is None or value.utcoffset() is None:
        raise MemoryContextValidationError(
            "temporal recall as_of timestamp must include timezone information"
        )
    return value


def _metadata_timestamp(
    metadata: ContextMetadataPayload,
    key: str,
) -> datetime | None:
    value: JSONValue | None = metadata.get(key)
    if value is None:
        return None
    try:
        return _AWARE_TIMESTAMP_ADAPTER.validate_python(value)
    except ValidationError:
        return None


def _single_metadata_id(
    metadata: ContextMetadataPayload,
    key: str,
) -> tuple[str, ...]:
    value: JSONValue | None = metadata.get(key)
    if not isinstance(value, str) or not value.strip():
        return ()
    normalized = value.strip()
    if not normalized.startswith("obsidian:"):
        normalized = f"obsidian:{normalized}"
    return (normalized,)


def _metadata_relation_summary(
    metadata: ContextMetadataPayload,
) -> tuple[str, ...]:
    summaries: list[str] = []
    for field in (
        "duplicates",
        "supports",
        "extends",
        "contradicts",
        "supersedes",
        "related",
    ):
        value: JSONValue | None = metadata.get(field)
        if not isinstance(value, list):
            continue
        for item in value:
            if not isinstance(item, dict):
                continue
            target = item.get("id")
            if isinstance(target, str) and target.strip():
                raw_id = target.strip()
                normalized_id = (
                    raw_id if raw_id.startswith("obsidian:") else f"obsidian:{raw_id}"
                )
                summaries.append(f"{field}:{normalized_id}")
    return tuple(dict.fromkeys(summaries))
