"""Shared scope, lifecycle, and candidate policies for Obsidian Context recall."""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import (
    DateTime,
    and_,
    bindparam,
    case,
    cast,
    false,
    func,
    literal_column,
    or_,
    true,
)
from sqlalchemy.sql.elements import ColumnElement

from app.memory.domain.contracts.context_recall_contracts import (
    ContextRecallFilter,
    ScopeIdentity,
)
from app.memory.domain.event_enum.context_enums import (
    ContextRecallLifecycleStatus,
    ContextScope,
)
from app.obsidian.domain.event_enum.obsidian_enums import (
    ObsidianIndexStatus,
)
from app.obsidian.infrastructure.models.obsidian_index_models import (
    ObsidianFileORM,
)

OBSIDIAN_MATCH_LIMIT_MULTIPLIER = 4


def _candidate_limit(limit: int) -> int:
    return limit * OBSIDIAN_MATCH_LIMIT_MULTIPLIER


def obsidian_scope_recall_clause(
    scope_filter: ScopeIdentity,
) -> ColumnElement[bool]:
    """Build a scope recall predicate backed by stored Obsidian recall columns."""
    file = ObsidianFileORM
    project = scope_filter.project
    private_project = (
        true()
        if project is None
        else or_(file.recall_project.is_(None), file.recall_project == project)
    )
    identities = {
        ContextScope.GLOBAL: true(),
        ContextScope.PROJECT: file.recall_project.is_not(None)
        if project is None
        else file.recall_project == bindparam("project"),
        ContextScope.AGENT: and_(
            private_project, file.recall_agent_id == bindparam("agent_id")
        ),
        ContextScope.USER: and_(
            private_project, file.recall_user_id == bindparam("user_id")
        ),
        ContextScope.SESSION: and_(
            private_project, file.recall_session_id == bindparam("session_id")
        ),
    }
    allowed = {scope.value: identities[scope] for scope in scope_filter.include_scopes}
    owner = or_(
        false(),
        *(and_(file.recall_scope == key, match) for key, match in allowed.items()),
    )
    # A narrower visibility must match independently before the candidate limit.
    visibility = func.upper(func.btrim(file.frontmatter_json["visibility"].as_string()))
    visible = case(
        {**allowed, ContextScope.GLOBAL.value: true()},
        value=func.coalesce(visibility, ContextScope.GLOBAL.value),
        else_=false(),
    )
    return and_(
        file.recall_workspace_id.is_(None)
        if scope_filter.workspace_id is None
        else file.recall_workspace_id == bindparam("workspace_id"),
        owner,
        visible,
    )


def recall_note_clause(recall_filter: ContextRecallFilter) -> ColumnElement[bool]:
    """Build query-time note predicates for entity, period, and created window.

    Kept out of ``_recall_visibility_conditions`` because embedding maintenance
    shares that helper and must keep embedding daily compacts.
    """
    frontmatter = ObsidianFileORM.frontmatter_json
    conditions: list[ColumnElement[bool]] = []
    if recall_filter.known_at is not None:
        # Later revisions must not exhaust the candidate budget before time validation.
        seen = func.coalesce(
            ObsidianFileORM.revision_seen_at,
            func.greatest(ObsidianFileORM.indexed_at, ObsidianFileORM.modified_at),
        )
        conditions.extend(
            (
                ObsidianFileORM.alexandria_type == "context",
                seen <= recall_filter.known_at,
                cast(
                    func.nullif(frontmatter["available_at"].as_string(), ""),
                    DateTime(timezone=True),
                )
                <= recall_filter.known_at,
                frontmatter["superseded_by_context_id"].as_string().is_(None),
                frontmatter["compact_granularity"].as_string().is_(None),
            )
        )
    if recall_filter.entity is not None:
        # Fixed JSON keys let generic prepared plans use the expression indexes.
        entity = frontmatter[literal_column("'entity'")]
        conditions.extend(
            (
                func.json_typeof(entity) == "string",
                func.btrim(entity.as_string()) == recall_filter.entity,
            )
        )
    if recall_filter.report_period is not None:
        key = literal_column(
            "'week'" if "-W" in recall_filter.report_period else "'date'"
        )
        conditions.append(frontmatter[key].as_string() == recall_filter.report_period)
    if not recall_filter.include_daily_compacts:
        conditions.append(
            frontmatter["compact_granularity"].as_string().is_distinct_from("daily")
        )
        conditions.append(
            frontmatter["document_type"]
            .as_string()
            .is_distinct_from("daily-temporal-compact")
        )
    # Keep the same fallback as ContextRecord when a dated file is only touched.
    created_at = func.coalesce(
        cast(
            func.nullif(frontmatter["created_at"].as_string(), ""),
            DateTime(timezone=True),
        ),
        ObsidianFileORM.revision_seen_at,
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
