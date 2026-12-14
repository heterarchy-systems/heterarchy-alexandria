"""Canonical frontmatter-authoritative current and historical Context recall."""

from __future__ import annotations

from datetime import datetime

from pydantic import TypeAdapter, ValidationError

from app.memory.application.contexts.records.context_service_ports import (
    ContextTemporalSearchPort,
)
from app.memory.application.retrieval.context_pack import build_context_pack
from app.memory.application.retrieval.temporal.memory_temporal_recall_policy import (
    include_temporal_match,
    state_is_current,
)
from app.memory.domain.contracts.temporal_recall_contracts import (
    MemoryTemporalRecallRequest,
)
from app.memory.domain.entities.context_read_models import ContextPack, ContextRecord
from app.memory.domain.entities.temporal_recall_entities import (
    MemoryTemporalRecallMatch,
    MemoryTemporalRecallPack,
    MemoryTemporalState,
)
from app.memory.domain.event_enum.temporal_recall_enums import MemoryTemporalRecallMode
from app.memory.domain.types.context_payload_types import ContextMetadataPayload
from app.shared.exceptions.memory_context_exceptions import MemoryContextValidationError
from app.shared.schemas.datetime_schemas import AwareTimestamp
from app.shared.types.extra_types import JSONValue
from app.shared.types.types_convert_utils import now_utc

_AWARE_TIMESTAMP_ADAPTER = TypeAdapter(AwareTimestamp)


class MemoryTemporalRecallService:
    """Apply canonical frontmatter temporal state to ranked Context search results."""

    def __init__(
        self,
        context_service: ContextTemporalSearchPort,
    ) -> None:
        """Initialize the frontmatter-authoritative temporal recall service.

        Args:
            context_service: Canonical Context search service dependency.
        """
        self._context_service = context_service

    async def recall(
        self,
        request: MemoryTemporalRecallRequest,
    ) -> MemoryTemporalRecallPack:
        """Return ranked Context matches visible from one temporal perspective.

        Args:
            request: Validated temporal recall request.

        Returns:
            Temporal recall pack filtered by canonical frontmatter validity.
        """
        query = request.query.strip()
        _validate_request(query, request.limit)
        search_limit = (
            request.limit
            if request.mode is MemoryTemporalRecallMode.ALL
            else min(request.limit * 3, 100)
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
        )
        return await self.apply_view(pack, request)

    async def apply_view(
        self,
        pack: ContextPack,
        request: MemoryTemporalRecallRequest,
        render_pack: bool = True,
    ) -> MemoryTemporalRecallPack:
        """Apply current, historical, or all-state policy to an existing pack.

        Canonical Obsidian frontmatter is the single authority for temporal
        validity and supersede state.

        Args:
            pack: Ranked candidate Context pack.
            request: Temporal filter parameters.
            render_pack: Whether to render markdown ``context_pack`` text.

        Returns:
            Temporal recall pack with filtered matches and rendered pack text.
        """
        query = request.query.strip()
        _validate_request(query, request.limit)
        now = now_utc()
        as_of = _resolved_as_of(request, now=now)
        matches: list[MemoryTemporalRecallMatch] = []
        warnings = list(pack.warnings)
        for match in pack.matches:
            state = temporal_state_from_context_metadata(match.context, now=now)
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
                    temporal_state=state,
                    is_current=state_is_current(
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
        underlying_matches = [item.match for item in matches]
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
            warnings=tuple(warnings),
            recall_scopes=tuple(pack.recall_scopes),
            matches=tuple(matches),
            context_pack=(
                build_context_pack(query, underlying_matches) if render_pack else ""
            ),
        )


def temporal_state_from_context_metadata(
    context: ContextRecord,
    *,
    now: datetime | None = None,
) -> MemoryTemporalState | None:
    """Restore temporal state from canonical Context frontmatter metadata.

    Legacy ``conflict_set_ids`` frontmatter keys on existing Vault notes are
    ignored for backward compatibility without requiring Vault rewrites.

    Args:
        context: Indexed Context record carrying canonical frontmatter metadata.
        now: Optional evaluation instant used to classify future ``valid_to``
            timestamps as still current; defaults to current UTC time.

    Returns:
        Restored temporal state, or None when no temporal frontmatter is set.
    """
    metadata = context.context_metadata
    recorded_at = _metadata_timestamp(metadata, "recorded_at")
    observed_at = _metadata_timestamp(metadata, "observed_at")
    valid_from = _metadata_timestamp(metadata, "valid_from")
    valid_to = _metadata_timestamp(metadata, "valid_to")
    superseded_by = _single_metadata_id(metadata, "superseded_by_context_id")
    supersedes = _single_metadata_id(metadata, "supersedes_context_id")
    relation_summary = _metadata_relation_summary(metadata)
    has_overlay = any(
        (
            recorded_at,
            observed_at,
            valid_from,
            valid_to,
            superseded_by,
            supersedes,
            relation_summary,
        )
    )
    if not has_overlay:
        return None
    reference_now = now if now is not None else now_utc()
    return MemoryTemporalState(
        context_id=context.id,
        recorded_at=recorded_at or context.created_at,
        observed_at=observed_at,
        valid_from=valid_from,
        valid_to=valid_to,
        is_current=(
            not context.is_archived
            and (valid_from is None or valid_from <= reference_now)
            and (valid_to is None or valid_to > reference_now)
            and not superseded_by
        ),
        superseded_by=superseded_by,
        supersedes=supersedes,
        relation_summary=relation_summary,
    )


def _validate_request(query: str, limit: int) -> None:
    """Validate shared temporal request bounds for search and apply-view calls.

    Args:
        query: Trimmed search query string.
        limit: Requested match limit.
    """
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
    """Resolve and validate the effective evaluation timestamp.

    Args:
        request: Validated temporal recall request.
        now: Current UTC timestamp.

    Returns:
        Timezone-aware evaluation instant.
    """
    if request.mode is MemoryTemporalRecallMode.HISTORICAL and request.as_of is None:
        raise MemoryContextValidationError(
            "historical temporal recall requires an explicit as_of timestamp"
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
