"""Apply validated scope identity boundaries to Context recall matches."""

from __future__ import annotations

from app.memory.domain.contracts.context_recall_contracts import ScopeIdentity
from app.memory.domain.entities.context_read_models import (
    ContextRecord,
    ContextSearchMatch,
)
from app.memory.domain.event_enum.context_enums import ContextScope


def context_matches_scope(
    context: ContextRecord,
    scope_filter: ScopeIdentity,
) -> bool:
    """Return whether one Context belongs to a requested scope lane."""
    if context.workspace_id != scope_filter.workspace_id:
        return False
    scope_value = context.scope
    if scope_value not in scope_filter.include_scopes:
        return False
    # Visibility may narrow access further but it cannot replace the owning scope.
    if context.visibility not in (ContextScope.GLOBAL, scope_value) and (
        context.visibility not in scope_filter.include_scopes
        or not _matches_identity(
            context=context, scope_filter=scope_filter, scope=context.visibility
        )
    ):
        return False
    return _matches_identity(
        context=context, scope_filter=scope_filter, scope=scope_value
    )


def _matches_identity(
    context: ContextRecord, scope_filter: ScopeIdentity, scope: ContextScope
) -> bool:
    if scope is ContextScope.GLOBAL:
        return True
    if scope_filter.project is not None and context.project not in (
        None,
        scope_filter.project,
    ):
        return False
    if scope is ContextScope.PROJECT:
        return context.project is not None and (
            scope_filter.project is None or context.project == scope_filter.project
        )
    if scope is ContextScope.AGENT:
        return context.agent_id == scope_filter.agent_id
    if scope is ContextScope.SESSION:
        return context.session_id == scope_filter.session_id
    if scope is ContextScope.USER:
        return context.user_id == scope_filter.user_id
    return False


def filter_context_matches(
    matches: list[ContextSearchMatch],
    scope_filter: ScopeIdentity,
) -> list[ContextSearchMatch]:
    """Revalidate retrieval results at the final aggregation boundary."""
    return [
        match for match in matches if context_matches_scope(match.context, scope_filter)
    ]
