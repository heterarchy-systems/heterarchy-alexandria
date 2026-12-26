"""Typed contracts for the agent-facing verified Obsidian upsert."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from app.memory.domain.event_enum.context_enums import ContextKind, MemoryFunction
from app.memory.domain.types.context_payload_types import ContextProvenancePayload
from app.obsidian.domain.contracts.obsidian_logical_identity import (
    ObsidianLogicalIdentity,
)
from app.obsidian.domain.event_enum.obsidian_enums import AlexandriaNoteType
from app.obsidian.domain.event_enum.obsidian_verified_upsert_enums import (
    ObsidianVerifiedCheckpointState,
    ObsidianVerifiedDuplicateSafety,
    ObsidianVerifiedProjectionStatus,
    ObsidianVerifiedUpsertOperation,
)

__all__ = (
    "LogicalIdentitySelector",
    "NoteIdSelector",
    "ObsidianVerifiedCheckpointState",
    "ObsidianVerifiedDuplicateSafety",
    "ObsidianVerifiedProjectionStatus",
    "ObsidianVerifiedUpsertCheckpoint",
    "ObsidianVerifiedUpsertOperation",
    "ObsidianVerifiedUpsertRequest",
    "ObsidianVerifiedUpsertResult",
    "ObsidianVerifiedUpsertSelector",
    "ObsidianVerifiedUpsertVerification",
    "PathSelector",
)


def _empty_provenance() -> ContextProvenancePayload:
    """Return the explicit empty provenance payload for agent writes."""
    return ContextProvenancePayload(
        source_actor_id=None,
        source_actor_type=None,
        source_run_id=None,
        external_run_id=None,
        artifact_refs=[],
        evidence_refs=[],
        confidence=None,
    )


@dataclass(frozen=True, slots=True, kw_only=True)
class ObsidianVerifiedUpsertRequest:
    """Validated internal command for one logical note write."""

    identity: ObsidianLogicalIdentity
    title: str
    body: str
    alexandria_type: AlexandriaNoteType
    idempotency_key: str
    expected_content_hash: str | None
    tags: tuple[str, ...] = ()
    provenance: ContextProvenancePayload = field(default_factory=_empty_provenance)
    source: str = "agent"
    available_at: datetime | None = None
    valid_from: datetime | None = None
    supersedes_context_id: str | None = None
    context_kind: ContextKind | None = None
    memory_function: MemoryFunction | None = None

    def __post_init__(self) -> None:
        """Normalize the collections and reject blank command identity."""
        if not self.title.strip():
            raise ValueError("verified upsert title is required")
        if not self.idempotency_key.strip():
            raise ValueError("verified upsert idempotency_key is required")
        if not self.source.strip():
            raise ValueError("verified upsert source is required")
        if self.alexandria_type != AlexandriaNoteType.CONTEXT and (
            self.available_at is not None
            or self.valid_from is not None
            or self.supersedes_context_id is not None
            or self.context_kind is not None
            or self.memory_function is not None
        ):
            raise ValueError(
                "Temporal and classification fields require a Context note"
            )
        for timestamp in (self.valid_from, self.available_at):
            if timestamp is not None and timestamp.utcoffset() is None:
                raise ValueError("Context timestamps must be timezone-aware")
        if self.supersedes_context_id is not None and (
            not self.supersedes_context_id.strip()
            or not self.identity.edition
            or self.available_at is None
            or self.valid_from is None
        ):
            raise ValueError(
                "A correction requires a prior ID, edition, available_at and valid_from"
            )


@dataclass(frozen=True, slots=True, kw_only=True)
class ObsidianVerifiedUpsertResult:
    """Truthful source, readback, and projection evidence for one upsert."""

    operation: ObsidianVerifiedUpsertOperation
    idempotency_key: str
    logical_identity: ObsidianLogicalIdentity
    note_id: str
    canonical_path: str
    content_hash: str
    version: int | None
    storage_status: ObsidianVerifiedProjectionStatus
    readback_verified: bool
    metadata_status: ObsidianVerifiedProjectionStatus
    fts_status: ObsidianVerifiedProjectionStatus
    vector_status: ObsidianVerifiedProjectionStatus
    graph_edge_index_status: ObsidianVerifiedProjectionStatus
    graph_projection_status: ObsidianVerifiedProjectionStatus
    duplicate_safety: ObsidianVerifiedDuplicateSafety
    warnings: tuple[str, ...] = ()
    error_code: str | None


@dataclass(frozen=True, slots=True, kw_only=True)
class LogicalIdentitySelector:
    """Canonical logical identity selector for verified-note diagnostics."""

    identity: ObsidianLogicalIdentity


@dataclass(frozen=True, slots=True, kw_only=True)
class NoteIdSelector:
    """Exact note identifier selector for verified-note diagnostics."""

    note_id: str

    def __post_init__(self) -> None:
        """Reject blank note identifier selectors."""
        if not self.note_id.strip():
            raise ValueError("verified upsert note_id selector must not be blank")


@dataclass(frozen=True, slots=True, kw_only=True)
class PathSelector:
    """Exact managed path selector for verified-note diagnostics."""

    path: str

    def __post_init__(self) -> None:
        """Reject blank path selectors."""
        if not self.path.strip():
            raise ValueError("verified upsert path selector must not be blank")


type ObsidianVerifiedUpsertSelector = (
    LogicalIdentitySelector | NoteIdSelector | PathSelector
)


@dataclass(frozen=True, slots=True, kw_only=True)
class ObsidianVerifiedUpsertVerification:
    """Composite diagnosis for one logical or exact note selector."""

    source_readable: bool
    canonical_identity_resolved: bool
    indexed: bool
    vector_current: bool | None
    graph_current: bool | None
    duplicate_safe: bool | None
    temporal_authority_consistent: bool | None
    note_id: str | None
    canonical_path: str | None
    content_hash: str | None
    version: int | None
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True, kw_only=True)
class ObsidianVerifiedUpsertCheckpoint:
    """Credential-free durable intent/result fence for one upsert."""

    state: ObsidianVerifiedCheckpointState
    request_hash: str
    logical_identity: ObsidianLogicalIdentity
    canonical_path: str
    title: str
    body_hash: str
    expected_content_hash: str | None
    note_id: str | None = None
    target_note_id: str | None = None
    content_hash: str | None = None
    version: int | None = None
    warnings: tuple[str, ...] = ()
