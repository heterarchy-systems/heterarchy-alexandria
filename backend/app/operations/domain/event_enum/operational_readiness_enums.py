"""Operational readiness status values."""

from __future__ import annotations

from enum import StrEnum


class OperationalGraphProjectionStatus(StrEnum):
    """Graph projection readiness status values."""

    READY = "ready"
    UNAVAILABLE = "unavailable"
    UNINITIALIZED = "uninitialized"
    UNKNOWN = "unknown"


class OperationalReadinessStatus(StrEnum):
    """Operational readiness states for knowledge retrieval safety."""

    UNKNOWN = "UNKNOWN"
    READY = "READY"
    DEGRADED_FTS_ONLY = "DEGRADED_FTS_ONLY"
    DEGRADED_PROJECTION_INTEGRITY = "DEGRADED_PROJECTION_INTEGRITY"
    RECOVERY_REQUIRED = "RECOVERY_REQUIRED"
    RECOVERING = "RECOVERING"
    VERIFYING = "VERIFYING"
    BLOCKED = "BLOCKED"
    FAILED = "FAILED"


class OperationalOverallStatus(StrEnum):
    """Operator-facing synthesis of service readiness."""

    READY = "READY"
    READY_WITH_WARNINGS = "READY_WITH_WARNINGS"
    DEGRADED = "DEGRADED"
    NOT_READY = "NOT_READY"
    RECOVERING = "RECOVERING"


class OperationalReadinessNextAction(StrEnum):
    """Recommended operator remediation and inspection actions."""

    INSPECT_VAULT_CONFIGURATION = "inspect_vault_configuration"
    REINDEX_VAULT = "reindex_vault"
    REINDEX_EMBEDDINGS = "reindex_embeddings"
    INSPECT_DATABASE = "inspect_database"
    REFRESH_PROJECTION_INTEGRITY = "refresh_projection_integrity"
    INSPECT_OBSIDIAN_INDEX_ERRORS = "inspect_obsidian_index_errors"
    REVIEW_OBSIDIAN_FRONTMATTER_SECURITY_ERRORS = (
        "review_obsidian_frontmatter_security_errors"
    )
    RESOLVE_DUPLICATE_CONTEXT_IDENTITY = "resolve_duplicate_context_identity"
    INSPECT_OBSIDIAN_PATH_SECURITY = "inspect_obsidian_path_security"
    INSPECT_OBSIDIAN_SOURCE_STORAGE = "inspect_obsidian_source_storage"
    INSPECT_OBSIDIAN_INDEX_STORAGE = "inspect_obsidian_index_storage"
    PLAN_INDEX_ERROR_REPAIRS = "plan_index_error_repairs"
    ALEXANDRIA_GRAPH_LIST_ISSUES = "heterarchy-alexandria graph care"


class OperationalReadinessWarningCode(StrEnum):
    """Diagnostic warning and blocker codes emitted during readiness probing."""

    METADATA_INDEX_UNAVAILABLE = "metadata_index_unavailable"
    METADATA_INDEX_SKIPPED_DATABASE_UNAVAILABLE = (
        "metadata_index_skipped_database_unavailable"
    )
    SOURCE_PROBE_UNAVAILABLE = "source_probe_unavailable"
    SOURCE_PATH_INVALID = "source_path_invalid"
    SOURCE_UNAVAILABLE = "source_unavailable"
    SOURCE_ROOT_UNAVAILABLE = "source_root_unavailable"
    SOURCE_UNREADABLE = "source_unreadable"
    RAG_HEALTH_UNAVAILABLE = "rag_health_unavailable"
    RAG_HEALTH_SKIPPED_DATABASE_UNAVAILABLE = "rag_health_skipped_database_unavailable"
    PROJECTION_INTEGRITY_UNAVAILABLE = "projection_integrity_unavailable"
    PROJECTION_INTEGRITY_SKIPPED_DATABASE_UNAVAILABLE = (
        "projection_integrity_skipped_database_unavailable"
    )
    GRAPH_PROJECTION_UNAVAILABLE = "graph_projection_unavailable"
    GRAPH_PROJECTION_SKIPPED_DATABASE_UNAVAILABLE = (
        "graph_projection_skipped_database_unavailable"
    )
    GRAPH_PROJECTION_UNCHECKED = "graph_projection_unchecked"
    GRAPH_PROJECTION_STATUS_ERROR = "graph_projection_status_error"
    DATABASE_UNREACHABLE = "database_unreachable"
    DATABASE_INTEGRITY_NOT_HEALTHY = "database_integrity_not_healthy"
    VAULT_NOT_FOUND = "vault_not_found"
    ALEXANDRIA_ROOT_NOT_FOUND = "alexandria_root_not_found"
    OBSIDIAN_STALE_NOTES_PRESENT = "obsidian_stale_notes_present"
    OBSIDIAN_ERROR_NOTES_PRESENT = "obsidian_error_notes_present"
    RAG_FTS_NOT_HEALTHY = "rag_fts_not_healthy"
    RAG_VECTOR_NOT_HEALTHY = "rag_vector_not_healthy"
    RAG_EMBEDDING_REINDEX_REQUIRED = "rag_embedding_reindex_required"
    RAG_EMBEDDING_NOT_HEALTHY = "rag_embedding_not_healthy"
    RAG_DEFAULT_STRATEGY_NOT_HYBRID = "rag_default_strategy_not_hybrid"
    RAG_STATUS_WARNINGS_PRESENT = "rag_status_warnings_present"
    PROJECTION_INTEGRITY_SNAPSHOT_MISSING = "projection_integrity_snapshot_missing"
    PROJECTION_INTEGRITY_SNAPSHOT_STALE = "projection_integrity_snapshot_stale"
    PROJECTION_INTEGRITY_SOURCE_REVISION_MISMATCH = (
        "projection_integrity_source_revision_mismatch"
    )
    PROJECTION_INTEGRITY_INVALID_NOTES = "projection_integrity_invalid_notes"
