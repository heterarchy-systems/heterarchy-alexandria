"""Operational readiness read models."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from app.memory.domain.entities.context_projection_integrity import (
    ContextProjectionIntegritySnapshot,
)
from app.memory.domain.entities.context_read_models import ContextEmbeddingSourceStatus
from app.memory.domain.event_enum.context_enums import RagHealthState, RagStrategy
from app.operations.domain.event_enum.operational_readiness_enums import (
    OperationalReadinessStatus,
)
from app.shared.types.extra_types import JSONObject


@dataclass(frozen=True, slots=True)
class OperationalVaultSnapshot:
    """Vault and index state used by operational readiness."""

    exists: bool
    readable: bool
    vault_path: str
    alexandria_root: str
    alexandria_root_exists: bool
    indexed_notes: int | None
    stale_notes: int | None
    error_notes: int | None


@dataclass(frozen=True, slots=True)
class OperationalGraphSnapshot:
    """Read-only PostgreSQL graph projection status evidence."""

    status: str
    enabled: bool
    node_count: int | None
    edge_count: int | None
    run_id: str | None
    projection_revision: str | None
    warnings: tuple[str, ...] = ()
    recommended_operation: str | None = None
    last_run_issue_total: int = 0


@dataclass(frozen=True, slots=True)
class OperationalDatabaseSnapshot:
    """Database state used by operational readiness."""

    reachable: bool
    integrity: str
    schema_version: str | None
    corruption_detected: bool = False


@dataclass(frozen=True, slots=True)
class OperationalRagSnapshot:
    """RAG state used by operational readiness."""

    fts: RagHealthState
    vector: RagHealthState
    embedding: RagHealthState
    effective_strategy: RagStrategy
    model_name: str
    dimensions: int
    fingerprint: JSONObject | None
    source_statuses: tuple[ContextEmbeddingSourceStatus, ...] = field(
        default_factory=tuple
    )
    warnings: tuple[str, ...] = field(default_factory=tuple)


@dataclass(slots=True)
class OperationalReadinessSnapshot:
    """Read-only operational readiness snapshot."""

    status: OperationalReadinessStatus
    ready: bool
    checked_at: datetime
    duration_ms: int
    vault: OperationalVaultSnapshot
    database: OperationalDatabaseSnapshot
    rag: OperationalRagSnapshot
    warnings: tuple[str, ...]
    blockers: tuple[str, ...]
    next_actions: tuple[str, ...]
    projection_integrity: ContextProjectionIntegritySnapshot
    graph: OperationalGraphSnapshot

    def __post_init__(self) -> None:
        """Normalize readiness findings and actions to immutable values."""
        self.warnings = tuple(self.warnings)
        self.blockers = tuple(self.blockers)
        self.next_actions = tuple(self.next_actions)
