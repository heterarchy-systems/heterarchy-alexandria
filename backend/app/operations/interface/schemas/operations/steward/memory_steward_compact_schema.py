"""Pydantic contracts for Memory Steward compact readiness and refresh."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Self

from pydantic import ConfigDict, Field, model_validator

from app.shared.schemas.common_schemas import StrictSchemaModel
from app.shared.type_validation.payload_list_filters import (
    OBJECT_LIST_ITEMS,
    STRING_LIST_ITEMS,
)
from app.shared.types.extra_types import JSONValue


class MemoryStewardReadinessPayload(StrictSchemaModel):
    """Base payload schema for Memory Steward readiness contracts."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        use_enum_values=True,
        validate_default=True,
    )


class RagStatusPayload(MemoryStewardReadinessPayload):
    """Validated RAG status fields used by steward readiness."""

    fts: str | None
    vector: str | None
    embedding: str | None
    warnings: Annotated[
        tuple[str, ...],
        Field(description="Diagnostic warnings reported by RAG status."),
        STRING_LIST_ITEMS,
    ] = ()

    @model_validator(mode="after")
    def _validate_all_or_none_states(self) -> Self:
        states = (self.fts, self.vector, self.embedding)
        present = sum(state is not None for state in states)
        if present not in (0, 3):
            raise ValueError(
                "RagStatusPayload requires fts, vector, and embedding to be all set or all None"
            )
        return self


class CurrentCompactSourceRefPayload(MemoryStewardReadinessPayload):
    """Validated current compact source-ref freshness fields."""

    source_id: str
    detail_path: str
    source_hash: str | None
    current_source_hash: str | None

    def hash_mismatched(self) -> bool:
        """Return whether stored and current source hashes conflict.

        Returns:
            True when both hashes are present and different.
        """
        return (
            self.source_hash is not None
            and self.current_source_hash is not None
            and self.source_hash != self.current_source_hash
        )


class CurrentCompactPayload(MemoryStewardReadinessPayload):
    """Validated CURRENT Memory Compact fields used by readiness."""

    id: str | None
    project: str | None
    status: str | None
    updated_at: str | None
    age_days: int | None
    max_age_days: int | None
    warnings: Annotated[
        tuple[str, ...],
        Field(description="Freshness or validation warnings on the current compact."),
        STRING_LIST_ITEMS,
    ] = ()
    source_refs: Annotated[
        tuple[CurrentCompactSourceRefPayload, ...],
        Field(description="Source references attached to the current compact."),
        OBJECT_LIST_ITEMS,
    ] = ()

    @model_validator(mode="after")
    def _validate_present_or_absent(self) -> Self:
        fields = (self.id, self.status, self.updated_at)
        present = sum(value is not None for value in fields)
        if present not in (0, 3):
            raise ValueError(
                "CurrentCompactPayload requires id, status, and updated_at to be all set or all None"
            )
        return self

    def calculated_age_days(self) -> int | None:
        """Calculate compact age from updated_at when possible.

        Returns:
            Non-negative age in days, or None when timestamp evidence is absent.
        """
        if self.updated_at is None:
            return None
        try:
            updated = datetime.fromisoformat(self.updated_at.replace("Z", "+00:00"))
        except ValueError:
            return None
        if updated.tzinfo is None or updated.utcoffset() is None:
            updated = updated.replace(tzinfo=UTC)
        now = datetime.now(UTC)
        return max((now - updated.astimezone(UTC)).days, 0)

    def has_source_hash_mismatch(self) -> bool:
        """Return whether attached source evidence reports changed content.

        Returns:
            True when any source ref has mismatched pinned vs current hash.
        """
        return any(source_ref.hash_mismatched() for source_ref in self.source_refs)


class CurrentCompactReviewScorePayload(MemoryStewardReadinessPayload):
    """Validated current compact review rubric score."""

    code: str
    label: str
    score: int
    required: bool
    reasons: Annotated[
        tuple[str, ...],
        Field(description="Reasons explaining the rubric item score."),
        STRING_LIST_ITEMS,
    ] = ()


class CurrentCompactReviewPayload(MemoryStewardReadinessPayload):
    """Validated current compact review summary."""

    compact_id: str
    verdict: str
    total_score: int
    max_score: int
    scores: Annotated[
        tuple[CurrentCompactReviewScorePayload, ...],
        Field(description="Per-criterion rubric scores."),
        OBJECT_LIST_ITEMS,
    ] = ()
    missing_refs: Annotated[
        tuple[str, ...],
        Field(description="Missing source references reported by review."),
        STRING_LIST_ITEMS,
    ] = ()
    contradictions: Annotated[
        tuple[str, ...],
        Field(description="Contradictions detected during review."),
        STRING_LIST_ITEMS,
    ] = ()
    stale_reasons: Annotated[
        tuple[str, ...],
        Field(description="Staleness reasons reported by review."),
        STRING_LIST_ITEMS,
    ] = ()
    recommended_actions: Annotated[
        tuple[str, ...],
        Field(description="Recommended remediation actions."),
        STRING_LIST_ITEMS,
    ] = ()


class NextActionPayload(MemoryStewardReadinessPayload):
    """Validated Memory Steward next-action fields."""

    priority: int
    code: str
    tool: str
    summary: str
    dry_run_first: bool


class CompactSourceRefPayload(MemoryStewardReadinessPayload):
    """Validated Memory Compact source reference fields."""

    source_type: str
    source_id: str
    title: str
    detail_path: str
    source_hash: str | None = None


class CompactRefreshDraftPayload(MemoryStewardReadinessPayload):
    """Validated compact refresh draft fields."""

    project: str | None
    covered_from: str
    covered_to: str
    status: str
    markdown_body: str
    source_refs: tuple[CompactSourceRefPayload, ...] = ()


class ReadinessToolOutputPayload(MemoryStewardReadinessPayload):
    """Response schema for Memory Steward compact readiness."""

    ready: bool
    status: str
    project: str | None
    rag: RagStatusPayload
    current_memory_compact: CurrentCompactPayload
    current_memory_compact_review: CurrentCompactReviewPayload | None
    warnings: tuple[str, ...] = ()
    next_actions: tuple[NextActionPayload, ...] = ()


class RefreshCurrentCompactOutputPayload(MemoryStewardReadinessPayload):
    """Response schema for Memory Steward compact refresh."""

    status: str
    apply: bool
    force: bool
    refresh_required: bool
    blocked_reasons: tuple[str, ...] = ()
    blocked_next_actions: tuple[NextActionPayload, ...] = ()
    readiness: ReadinessToolOutputPayload
    compact_draft: CompactRefreshDraftPayload
    created: JSONValue | None
    post_refresh_readiness: ReadinessToolOutputPayload


class MemoryStewardCompactRefreshRequest(StrictSchemaModel):
    """Request schema for backend Memory Steward compact refresh."""

    project: str | None = None
    max_compact_age_days: int = Field(default=30, ge=1, le=365_000)
    apply: bool = False
    force: bool = False
    covered_to: str | None = None
    draft_only: bool = False
    source_refs: list[CompactSourceRefPayload] | None = None
    semantic_template: dict[str, str] | str | None = None
    final_markdown: str | None = None
