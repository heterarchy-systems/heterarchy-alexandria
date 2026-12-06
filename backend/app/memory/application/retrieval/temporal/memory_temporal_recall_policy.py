"""Pure temporal filtering policy for canonical frontmatter Context recall."""

from __future__ import annotations

from datetime import datetime

from app.memory.domain.entities.context_read_models import ContextRecord
from app.memory.domain.entities.temporal_recall_entities import MemoryTemporalState
from app.memory.domain.event_enum.temporal_recall_enums import MemoryTemporalRecallMode


def state_is_valid_at(
    state: MemoryTemporalState | None,
    context: ContextRecord,
    as_of: datetime,
) -> bool:
    """Return whether one Context was valid at the requested instant.

    Args:
        state: Canonical frontmatter temporal state, if present.
        context: Indexed Context record.
        as_of: Target point-in-time UTC instant.

    Returns:
        True when the Context was valid at ``as_of``.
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


def state_is_current(
    state: MemoryTemporalState | None,
    context: ContextRecord,
    now: datetime,
) -> bool:
    """Return whether one Context is the current valid memory at ``now``.

    Args:
        state: Canonical frontmatter temporal state, if present.
        context: Indexed Context record.
        now: Current UTC evaluation instant.

    Returns:
        True when the Context is active, un-superseded, and valid at ``now``.
    """
    if context.is_archived:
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
        mode: Requested temporal lens (CURRENT, HISTORICAL, or ALL).
        state: Canonical frontmatter temporal state, if present.
        context: Indexed Context record.
        as_of: Target historical instant.
        now: Current UTC evaluation instant.

    Returns:
        True when the Context match belongs in the requested temporal view.
    """
    if mode is MemoryTemporalRecallMode.ALL:
        return True
    if mode is MemoryTemporalRecallMode.HISTORICAL:
        return state_is_valid_at(state=state, context=context, as_of=as_of)
    return state_is_current(state=state, context=context, now=now)
