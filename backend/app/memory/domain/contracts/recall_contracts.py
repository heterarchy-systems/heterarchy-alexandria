"""Typed contracts for the high-level agent-facing recall operation."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from app.memory.domain.entities.context_read_models import ContextSearchMatch
from app.memory.domain.event_enum.context_enums import (
    ContextKind,
    ContextRecallLifecycleStatus,
    ContextScope,
    RagStrategy,
)
from app.memory.domain.event_enum.recall_enums import RecallScopeMode
from app.obsidian.domain.contracts.obsidian_logical_identity import (
    ObsidianLogicalIdentity,
)


@dataclass(frozen=True, slots=True, kw_only=True)
class RecallNoteIdSelector:
    """Exact note identifier selector evaluated before retrieval-index search."""

    note_id: str

    def __post_init__(self) -> None:
        """Reject blank note identifier selectors."""
        if not self.note_id.strip():
            raise ValueError("exact note_id selector must not be blank")


@dataclass(frozen=True, slots=True, kw_only=True)
class RecallPathSelector:
    """Exact vault-relative path selector evaluated before retrieval-index search."""

    path: str

    def __post_init__(self) -> None:
        """Reject blank path selectors."""
        if not self.path.strip():
            raise ValueError("exact path selector must not be blank")


@dataclass(frozen=True, slots=True, kw_only=True)
class RecallLogicalIdentitySelector:
    """Exact logical identity selector evaluated before retrieval-index search."""

    logical_identity: ObsidianLogicalIdentity


type RecallExactSelector = (
    RecallNoteIdSelector | RecallPathSelector | RecallLogicalIdentitySelector
)


@dataclass(frozen=True, slots=True, kw_only=True)
class RecallRequest:
    """Validated internal request for one bounded high-level recall."""

    query: str
    limit: int = 5
    scope_mode: RecallScopeMode = RecallScopeMode.AUTO
    include_scopes: tuple[ContextScope, ...] = ()
    project: str | None
    workspace_id: str | None
    agent_id: str | None
    session_id: str | None
    user_id: str | None
    related_projects: tuple[str, ...] = ()
    selector: RecallExactSelector | None
    exact_only: bool = False
    as_of: datetime | None
    known_at: datetime | None
    report_period: str | None = None
    entity: str | None = None
    strategy: RagStrategy = RagStrategy.HYBRID
    kind: ContextKind | None
    include_lifecycle_statuses: tuple[ContextRecallLifecycleStatus, ...] = ()


class RecallExactSelectorResolver(Protocol):
    """Resolve exact selectors through the canonical source-read authority."""

    async def resolve(
        self,
        selector: RecallExactSelector,
        known_at: datetime | None = None,
    ) -> tuple[ContextSearchMatch, ...]:
        """Return source-backed exact matches; the caller applies the scope filter."""
