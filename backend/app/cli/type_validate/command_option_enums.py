"""Feature-owned command option enums."""

from __future__ import annotations

from enum import StrEnum


class RequiredMcpTool(StrEnum):
    """Core 5 MCP tools verified by live MCP smoke checks."""

    CONTEXT_BRIEF = "alexandria_context_brief"
    RECALL = "alexandria_recall"
    READ_NOTE = "alexandria_read_note"
    VERIFIED_UPSERT = "alexandria_verified_upsert"
    RELATE = "alexandria_relate"


class GraphCareAction(StrEnum):
    """Graph projection status, rebuild, and issue listing actions."""

    PROJECTION_STATUS = "projection_status"
    LIST_ISSUES = "list_issues"
    REBUILD_PROJECTION = "rebuild_projection"


class MaintenanceQueueAction(StrEnum):
    """Queue inspection, job polling, and dead-letter workflow actions."""

    QUEUE_STATUS = "queue_status"
    JOBS = "jobs"
    DLQ_LIST = "dlq_list"
    DLQ_INSPECT = "dlq_inspect"
    DLQ_RETRY = "dlq_retry"


class MutationOperationKindOption(StrEnum):
    """Fenced mutation kinds supported by durable outcome queries."""

    NOTE_WRITE = "note_write"
    VERIFIED_UPSERT = "verified_upsert"
    RELATE = "relate"
