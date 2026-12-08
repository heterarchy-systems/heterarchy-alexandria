"""Feature-owned command option enums."""

from __future__ import annotations

from enum import StrEnum


class RequiredMcpTool(StrEnum):
    """MCP tools required for Memory Steward maintenance checks."""

    MEMORY_STEWARD_READINESS = "alexandria_memory_steward_readiness"
    MEMORY_STEWARD_REFRESH_CURRENT_COMPACT = (
        "alexandria_memory_steward_refresh_current_compact"
    )


class StewardReadinessMode(StrEnum):
    """Inspection modes for Memory Steward readiness checks."""

    COMPACT = "compact"
    DIAGNOSE = "diagnose"
    SEAL = "seal"


class GraphCareAction(StrEnum):
    """Graph projection, issue, orphan census, and relation-suggestion actions."""

    PROJECTION_STATUS = "projection_status"
    LIST_ISSUES = "list_issues"
    REBUILD_PROJECTION = "rebuild_projection"
    LIST_ORPHANS = "list_orphans"
    ORPHAN_STATUS = "orphan_status"
    ACKNOWLEDGE_ORPHAN = "acknowledge_orphan"
    SUGGEST_RELATIONS = "suggest_relations"


class OrphanDecision(StrEnum):
    """Explicit operator dispositions for acknowledged graph orphans."""

    ACKNOWLEDGED_STANDALONE = "ACKNOWLEDGED_STANDALONE"
    IGNORED_WITH_REASON = "IGNORED_WITH_REASON"


class MaintenanceQueueAction(StrEnum):
    """Queue inspection, job polling, and dead-letter workflow actions."""

    QUEUE_STATUS = "queue_status"
    JOBS = "jobs"
    DLQ_LIST = "dlq_list"
    DLQ_INSPECT = "dlq_inspect"
    DLQ_RECONCILE = "dlq_reconcile"
    DLQ_RETRY = "dlq_retry"
    DLQ_RETIRE = "dlq_retire"


class MutationOperationKindOption(StrEnum):
    """Fenced mutation kinds supported by durable outcome queries."""

    NOTE_WRITE = "note_write"
    VERIFIED_UPSERT = "verified_upsert"
    RELATE = "relate"
