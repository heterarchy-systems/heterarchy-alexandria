"""Gates and freshness policy for CURRENT Memory Compacts."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from app.memory.application.contexts.records.context_service_ports import (
    ContextReadinessPort,
)
from app.memory.domain.entities.context_read_models import RagDependencyHealth
from app.memory.domain.entities.memory_compact import MemoryCompact
from app.memory.domain.event_enum.context_enums import RagHealthState
from app.memory.domain.event_enum.memory_compact_enums import (
    MemoryStewardReadinessWarningCode as _WarnCode,
)
from app.shared.exceptions.memory_compact_exceptions import (
    CurrentCompactRagGateBlockedError,
)
from app.shared.types.extra_types import JSONObject


@dataclass(frozen=True, slots=True)
class CurrentCompactRagGatePass:
    """Evidence that retrieval was healthy when a CURRENT compact was admitted."""

    checked_at: datetime
    fingerprint: JSONObject | None
    warnings: tuple[str, ...]


async def require_rag_healthy_for_current(
    readiness: ContextReadinessPort,
) -> CurrentCompactRagGatePass:
    """Admit CURRENT creation or promotion only while retrieval is healthy.

    Args:
        readiness: Context RAG readiness reader.

    Returns:
        Passed gate evidence for the compact response.

    Raises:
        CurrentCompactRagGateBlockedError: If RAG status is unreadable or any
            component is unhealthy.
    """
    try:
        health = await readiness.rag_health_with_index_status()
    # Broad catch justified: any readiness failure must block, never admit.
    except Exception as exc:
        raise _blocked((_WarnCode.RAG_STATUS_UNAVAILABLE.value,), ()) from exc
    blockers = rag_health_blockers(health)
    if blockers:
        raise _blocked(blockers, tuple(health.warnings))
    return CurrentCompactRagGatePass(
        checked_at=datetime.now(UTC),
        fingerprint=health.fingerprint,
        warnings=tuple(health.warnings),
    )


def rag_health_blockers(health: RagDependencyHealth) -> tuple[str, ...]:
    """Return the ordered warning codes that block a CURRENT compact."""
    blockers: list[str] = []
    if health.fts is not RagHealthState.HEALTHY:
        blockers.append(_WarnCode.RAG_FTS_NOT_HEALTHY.value)
    if health.vector is not RagHealthState.HEALTHY:
        blockers.append(_WarnCode.RAG_VECTOR_NOT_HEALTHY.value)
    if health.embedding is RagHealthState.REINDEX_REQUIRED:
        blockers.append(_WarnCode.RAG_EMBEDDING_REINDEX_REQUIRED.value)
    elif health.embedding is not RagHealthState.HEALTHY:
        blockers.append(_WarnCode.RAG_EMBEDDING_NOT_HEALTHY.value)
    if health.warnings:
        blockers.append(_WarnCode.RAG_STATUS_WARNINGS_PRESENT.value)
    return tuple(blockers)


def rag_recovery_tools(blockers: tuple[str, ...]) -> tuple[str, ...]:
    """Recommend CLI recovery commands that resolve the given blockers.

    Args:
        blockers: Ordered RAG warning codes blocking CURRENT promotion.

    Returns:
        CLI command strings for resolving the reported blockers.
    """
    reindex = _WarnCode.RAG_EMBEDDING_REINDEX_REQUIRED.value
    tools: list[str] = []
    if reindex in blockers:
        tools.append("heterarchy-alexandria ops reindex")
    if not tools or any(blocker != reindex for blocker in blockers):
        tools.append("heterarchy-alexandria ops rag-status")
    return tuple(tools)


def current_compact_freshness_warnings(
    compact: MemoryCompact, max_compact_age_days: int
) -> list[str]:
    """Flag a CURRENT compact whose last review or update is too old."""
    freshness_reference = compact.reviewed_at or compact.updated_at
    if datetime.now(UTC) - freshness_reference > timedelta(days=max_compact_age_days):
        return [_WarnCode.CURRENT_MEMORY_COMPACT_STALE.value]
    return []


def _blocked(
    blockers: tuple[str, ...], warnings: tuple[str, ...]
) -> CurrentCompactRagGateBlockedError:
    """Build the typed block error with recovery advice."""
    return CurrentCompactRagGateBlockedError(
        components=blockers,
        warnings=warnings,
        recommended_recovery_tools=rag_recovery_tools(blockers),
    )
