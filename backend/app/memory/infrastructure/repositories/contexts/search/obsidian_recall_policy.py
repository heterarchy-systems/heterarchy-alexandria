"""Shared scope, lifecycle, and candidate policies for Obsidian Context recall."""

from __future__ import annotations

from functools import lru_cache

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
    return _scope_clause(
        scope_filter.include_scopes,
        scope_filter.project is not None,
        scope_filter.workspace_id is not None,
    )


@lru_cache(maxsize=32)
def _scope_clause(
    scopes: tuple[ContextScope, ...], by_project: bool, by_workspace: bool
) -> ColumnElement[bool]:
    file = ObsidianFileORM
    private_project = (
        or_(file.recall_project.is_(None), file.recall_project == bindparam("project"))
        if by_project
        else true()
    )
    identities = {
        ContextScope.GLOBAL: true(),
        ContextScope.PROJECT: file.recall_project.is_not(None)
        if not by_project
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
    allowed = {scope.value: identities[scope] for scope in scopes}
    owner = or_(
        false(),
        *(and_(file.recall_scope == key, match) for key, match in allowed.items()),
    )
    # A narrower visibility must match independently before the candidate limit.
    visible = case(
        {**allowed, ContextScope.GLOBAL.value: true()},
        value=file.recall_visibility,
        else_=false(),
    )
    return and_(
        file.recall_workspace_id.is_(None)
        if not by_workspace
        else file.recall_workspace_id == bindparam("workspace_id"),
        owner,
        visible,
    )


type RecallConditions = tuple[ColumnElement[bool], ...]

# Only fixed SQL and named binds are shared. No note, identity or date values live here.
_file = ObsidianFileORM
_frontmatter = _file.frontmatter_json
_created = func.coalesce(
    cast(_file.recall_created_at, DateTime(timezone=True)),
    _file.revision_seen_at,
    _file.modified_at,
)
_entity = _frontmatter[literal_column("'entity'")]
_ENTITY = and_(
    func.json_typeof(_entity) == "string",
    func.btrim(_entity.as_string()) == bindparam("recall_entity"),
)
_BEFORE = _created < bindparam("recall_before")
_AFTER = _created >= bindparam("recall_after")
_NOT_DAILY = _file.recall_is_daily.is_(False)
_WEEK = _frontmatter[literal_column("'week'")].as_string() == bindparam("recall_period")
_DAY = _frontmatter[literal_column("'date'")].as_string() == bindparam("recall_period")
_KNOWN = and_(
    _file.alexandria_type == "context",
    func.coalesce(
        _file.revision_seen_at, func.greatest(_file.indexed_at, _file.modified_at)
    )
    <= bindparam("recall_known_at"),
    cast(
        func.nullif(_frontmatter["available_at"].as_string(), ""),
        DateTime(timezone=True),
    )
    <= bindparam("recall_known_at"),
    _frontmatter["superseded_by_context_id"].as_string().is_(None),
    _frontmatter["compact_granularity"].as_string().is_(None),
)


def recall_conditions(recall_filter: ContextRecallFilter) -> RecallConditions:
    """Build cacheable predicates for ranked candidates and their fenced readback."""
    clauses = [
        *_recall_visibility_conditions(recall_filter.lifecycle_statuses),
        obsidian_scope_recall_clause(recall_filter.scope_identity),
    ]
    if recall_filter.known_at is not None:
        clauses.append(_KNOWN)
    if recall_filter.entity is not None:
        clauses.append(_ENTITY)
    if recall_filter.report_period is not None:
        clauses.append(_WEEK if "-W" in recall_filter.report_period else _DAY)
    if not recall_filter.include_daily_compacts:
        clauses.append(_NOT_DAILY)
    if recall_filter.created_after is not None:
        clauses.append(_AFTER)
    if recall_filter.created_before is not None:
        clauses.append(_BEFORE)
    return tuple(clauses)


@lru_cache(maxsize=16)
def _recall_visibility_conditions(
    include_lifecycle_statuses: tuple[ContextRecallLifecycleStatus, ...] | None,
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
