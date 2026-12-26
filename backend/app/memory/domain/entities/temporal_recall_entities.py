"""Domain entities for canonical frontmatter-backed temporal Context recall."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from app.memory.domain.entities.context_read_models import ContextSearchMatch
from app.memory.domain.event_enum.context_enums import ContextScope, RagStrategy
from app.memory.domain.event_enum.temporal_recall_enums import MemoryTemporalRecallMode


@dataclass(frozen=True, slots=True, kw_only=True)
class MemoryTemporalState:
    """Temporal and lineage metadata restored from canonical Context frontmatter."""

    context_id: str
    recorded_at: datetime
    observed_at: datetime | None
    available_at: datetime | None
    valid_from: datetime | None
    valid_to: datetime | None
    is_current: bool
    superseded_by: tuple[str, ...] = ()
    supersedes: tuple[str, ...] = ()
    relation_summary: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True, kw_only=True)
class MemoryTemporalRecallMatch:
    """One Context search match enriched with canonical temporal metadata."""

    match: ContextSearchMatch
    temporal_state: MemoryTemporalState | None
    is_current: bool
    superseded_by: tuple[str, ...] = ()
    supersedes: tuple[str, ...] = ()
    relation_summary: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True, kw_only=True)
class MemoryTemporalRecallPack:
    """Context recall result viewed from a current, historical, or all-state lens."""

    query: str
    mode: MemoryTemporalRecallMode
    as_of: datetime | None
    strategy: RagStrategy
    effective_strategy: RagStrategy
    warnings: tuple[str, ...]
    recall_scopes: tuple[ContextScope, ...]
    matches: tuple[MemoryTemporalRecallMatch, ...]
