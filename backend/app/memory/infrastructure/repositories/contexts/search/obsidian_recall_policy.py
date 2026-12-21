"""Shared scope, lifecycle, and candidate policies for Obsidian Context recall."""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import DateTime, and_, cast, func, true
from sqlalchemy.sql.elements import ColumnElement

from app.memory.domain.contracts.context_recall_contracts import (
    ContextRecallFilter,
    ScopeIdentity,
)
from app.memory.domain.event_enum.context_enums import (
    ContextRecallLifecycleStatus,
)
from app.memory.infrastructure.repositories.contexts.records.scope_recall_filter import (
    ScopeRecallColumns,
    scope_recall_clause,
)
from app.obsidian.domain.event_enum.obsidian_enums import (
    ObsidianIndexStatus,
)
from app.obsidian.infrastructure.models.obsidian_index_models import (
    ObsidianFileORM,
)

OBSIDIAN_MATCH_LIMIT_MULTIPLIER = 4


def _candidate_limit(limit: int) -> int:
    """Execute candidate limit.

    Args:
        limit: Maximum number of items to process or return.
    """
    return max(limit, limit * OBSIDIAN_MATCH_LIMIT_MULTIPLIER)


def obsidian_scope_recall_clause(
    scope_filter: ScopeIdentity,
) -> ColumnElement[bool]:
    """Build a scope recall predicate backed by stored Obsidian recall columns.

    Args:
        scope_filter: Validated scope identity filter.

    Returns:
        SQLAlchemy boolean predicate over stored Obsidian recall columns.
    """
    return scope_recall_clause(
        ScopeRecallColumns(
            scope=ObsidianFileORM.recall_scope,
            project=ObsidianFileORM.recall_project,
            agent_id=ObsidianFileORM.recall_agent_id,
            user_id=ObsidianFileORM.recall_user_id,
            session_id=ObsidianFileORM.recall_session_id,
            workspace_id=ObsidianFileORM.recall_workspace_id,
        ),
        scope_filter,
    )


def recall_note_clause(recall_filter: ContextRecallFilter) -> ColumnElement[bool]:
    """Build query-time note predicates for daily compacts and the created window.

    Kept out of ``_recall_visibility_conditions`` because embedding maintenance
    shares that helper and must keep embedding daily compacts.

    Args:
        recall_filter: Validated Context recall filter.

    Returns:
        SQLAlchemy boolean predicate over Obsidian note rows.
    """
    frontmatter = ObsidianFileORM.frontmatter_json
    conditions: list[ColumnElement[bool]] = []
    if not recall_filter.include_daily_compacts:
        conditions.append(
            frontmatter["compact_granularity"].as_string().is_distinct_from("daily")
        )
        conditions.append(
            frontmatter["document_type"]
            .as_string()
            .is_distinct_from("daily-temporal-compact")
        )
    # Mirrors ContextRecord.created_at: frontmatter created_at, else file mtime.
    created_at = func.coalesce(
        cast(
            func.nullif(frontmatter["created_at"].as_string(), ""),
            DateTime(timezone=True),
        ),
        ObsidianFileORM.modified_at,
    )
    if recall_filter.created_after is not None:
        conditions.append(created_at >= recall_filter.created_after)
    if recall_filter.created_before is not None:
        conditions.append(created_at < recall_filter.created_before)
    return and_(true(), *conditions)


def _recall_visibility_conditions(
    include_lifecycle_statuses: Sequence[ContextRecallLifecycleStatus] | None,
) -> tuple[ColumnElement[bool], ...]:
    """Execute recall visibility conditions.

    Args:
        include_lifecycle_statuses: Whether to include lifecycle statuses.
    """
    return (
        ObsidianFileORM.index_status == ObsidianIndexStatus.INDEXED.value,
        ObsidianFileORM.recall_status.in_(
            ContextRecallLifecycleStatus.obsidian_values(include_lifecycle_statuses)
        ),
        ~ObsidianFileORM.relative_path.like("\\_Ops/%", escape="\\"),
        ~ObsidianFileORM.relative_path.like("%/\\_Ops/%", escape="\\"),
    )


def _default_recall_visibility_conditions() -> tuple[ColumnElement[bool], ...]:
    """Return default SQL predicates restricting recall to active indexed notes."""
    return _recall_visibility_conditions(None)
