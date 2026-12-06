"""Application input contracts for canonical temporal Context recall."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from app.memory.domain.event_enum.context_enums import (
    ContextKind,
    ContextRecallLifecycleStatus,
    ContextScope,
    RagStrategy,
)
from app.memory.domain.event_enum.temporal_recall_enums import MemoryTemporalRecallMode


@dataclass(frozen=True, slots=True, kw_only=True)
class MemoryTemporalRecallRequest:
    """Recall Contexts through an explicit temporal perspective."""

    query: str
    mode: MemoryTemporalRecallMode = MemoryTemporalRecallMode.CURRENT
    as_of: datetime | None = None
    strategy: RagStrategy = RagStrategy.HYBRID
    limit: int = 5
    project: str | None = None
    kind: ContextKind | None = None
    include_scopes: tuple[ContextScope, ...] = ()
    workspace_id: str | None = None
    agent_id: str | None = None
    user_id: str | None = None
    session_id: str | None = None
    include_lifecycle_statuses: tuple[ContextRecallLifecycleStatus, ...] = ()
