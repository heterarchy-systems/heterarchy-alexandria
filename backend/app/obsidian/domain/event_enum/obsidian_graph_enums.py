"""Feature-owned obsidian graph enums."""

from __future__ import annotations

from enum import StrEnum


class ObsidianGraphProjectionIssueCode(StrEnum):
    """Reasons an indexed row cannot be projected without qualification."""

    INDEX_ERROR = "index_error"
    MISSING_TARGET_NOTE = "missing_target_note"
    AMBIGUOUS_TARGET_NOTE = "ambiguous_target_note"


class ObsidianGraphDirection(StrEnum):
    """Direction of one projected relationship relative to a requested note."""

    OUTGOING = "outgoing"
    INCOMING = "incoming"


class ObsidianGraphTraversalDirection(StrEnum):
    """Direction for one bounded active-projection traversal request."""

    OUTGOING = "outgoing"
    INCOMING = "incoming"
    BOTH = "both"


class ObsidianGraphContextSignalType(StrEnum):
    """Provider-owned semantic classification for Context graph evidence."""

    GRAPH_PROXIMITY = "graph_proximity"
    LINEAGE = "lineage"
    DUPLICATE_CANDIDATE = "duplicate_candidate"
    SUPERSEDES_CANDIDATE = "supersedes_candidate"
    RESUME_PATH = "resume_path"
    IMPACT_ANALYSIS = "impact_analysis"


class GraphProjectionRebuildStatus(StrEnum):
    """Outcome of one explicit graph projection rebuild."""

    COMPLETED = "completed"
    FAILED = "failed"


class GraphProjectionStatus(StrEnum):
    """Availability of the published graph projection."""

    UNINITIALIZED = "uninitialized"
    READY = "ready"
    UNAVAILABLE = "unavailable"


class GraphProjectionOperationFailureCode(StrEnum):
    """Failure boundaries reported by projection operations."""

    SOURCE_BUILD_FAILED = "source_build_failed"
    ADAPTER_WRITE_FAILED = "adapter_write_failed"
    ADAPTER_ABORT_FAILED = "adapter_abort_failed"
    ADAPTER_STATUS_FAILED = "adapter_status_failed"
