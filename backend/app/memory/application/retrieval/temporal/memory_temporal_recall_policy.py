"""Pure temporal filtering policy for canonical frontmatter Context recall."""

from __future__ import annotations

from datetime import datetime

from app.memory.domain.entities.context_read_models import ContextRecord
from app.memory.domain.entities.temporal_recall_entities import MemoryTemporalState
from app.memory.domain.event_enum.context_enums import ContextKind
from app.memory.domain.event_enum.temporal_recall_enums import MemoryTemporalRecallMode


def state_is_valid_at(
    state: MemoryTemporalState | None,
    context: ContextRecord,
    as_of: datetime,
) -> bool:
    """Return whether one Context was valid at the requested instant.

    Args:
        as_of: Target point-in-time UTC instant.
    """
    if state is None:
        return context.created_at <= as_of
    effective_start = (
        state.valid_from
        if state.valid_from is not None
        else (state.recorded_at or context.created_at)
    )
    if effective_start > as_of:
        return False
    return state.valid_to is None or as_of <= state.valid_to


def revision_known_at(
    state: MemoryTemporalState | None,
    context: ContextRecord,
    cutoff: datetime,
    seen_at: datetime | None,
) -> bool:
    """Require both source availability and local evidence for this exact revision."""
    if (
        state is None
        or state.available_at is None
        or seen_at is None
        or state.superseded_by
        or context.is_archived
    ):
        return False
    # Derived compacts do not prove the dates of all their inputs.
    if (
        context.kind in (ContextKind.COMPACT, ContextKind.USAGE)
        or context.context_metadata.get("authority") == "DERIVED"
        or context.context_metadata.get("compact_granularity")
        or not context.context_metadata.get("content_hash")
    ):
        return False
    return (
        state.available_at <= cutoff
        and seen_at <= cutoff
        and state.recorded_at <= cutoff
        and context.created_at <= cutoff
        and context.updated_at <= cutoff
        and (state.observed_at is None or state.observed_at <= cutoff)
    )


def state_is_current(
    state: MemoryTemporalState | None,
    context: ContextRecord,
    now: datetime,
) -> bool:
    """Return whether one Context is the current valid memory at ``now``.

    Args:
        now: Current UTC evaluation instant.

    Returns:
        True when the Context is active, un-superseded, and valid at ``now``.
    """
    if context.is_archived or context.context_metadata.get(
        "lifecycle_status", "active"
    ).lower() not in {
        "active",
        "current",
        "saved",
        "saved_with_warnings",
        "redacted_and_saved",
    }:
        return False
    if state is None:
        return context.created_at <= now
    return state.is_current and state_is_valid_at(
        state=state,
        context=context,
        as_of=now,
    )


def include_temporal_match(
    mode: MemoryTemporalRecallMode,
    state: MemoryTemporalState | None,
    context: ContextRecord,
    as_of: datetime,
    now: datetime,
) -> bool:
    """Apply the selected temporal perspective to one Context match.

    Args:
        now: Current UTC evaluation instant.

    Returns:
        True when the Context match belongs in the requested temporal view.
    """
    if mode is MemoryTemporalRecallMode.ALL:
        return True
    if mode is MemoryTemporalRecallMode.HISTORICAL:
        return state_is_valid_at(state=state, context=context, as_of=as_of)
    return state_is_current(state=state, context=context, now=now)
