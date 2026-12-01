"""Shared exceptions for Memory Compact bounded-context use cases."""

from __future__ import annotations


class MemoryCompactDomainError(RuntimeError):
    """Base Memory Compact domain exception."""


class MemoryCompactNotFoundError(MemoryCompactDomainError):
    """Raised when a Memory Compact artifact cannot be located."""


class MemoryCompactValidationError(MemoryCompactDomainError):
    """Raised when a Memory Compact invariant is violated."""


class MemoryResumePackageValidationError(MemoryCompactValidationError):
    """Raised when a resume package draft or artifact violates its contract."""


class MemoryResumePackageEvidenceNotFoundError(MemoryResumePackageValidationError):
    """Raised when a resume package references a Context that is not stored."""


class MemoryResumePackageRequestConflictError(MemoryResumePackageValidationError):
    """Raised when a sealed request id is retried with different content."""


class MemoryCompactReviewConflictError(MemoryCompactDomainError):
    """The compact body or review drifted from the reviewed receipt."""


class CurrentCompactRagGateBlockedError(MemoryCompactDomainError):
    """CURRENT creation or promotion is blocked by unhealthy retrieval."""

    def __init__(
        self,
        components: tuple[str, ...],
        warnings: tuple[str, ...],
        recommended_recovery_tools: tuple[str, ...],
    ) -> None:
        """Capture the blocking components and the recovery advice.

        Args:
            components: Blocking RAG component warning codes.
            warnings: Diagnostic warnings reported by RAG status.
            recommended_recovery_tools: Registered MCP tools that resolve them.
        """
        super().__init__("blocked_by_rag_health")
        self.components = components
        self.warnings = warnings
        self.recommended_recovery_tools = recommended_recovery_tools

    def route_detail(self) -> dict[str, str | bool | list[str]]:
        """Return the stable HTTP error detail.

        Returns:
            Structured RAG health gate block payload.
        """
        return {
            "error": "blocked_by_rag_health",
            "gate_status": "blocked",
            "components": list(self.components),
            "warnings": list(self.warnings),
            "recommended_recovery_tools": list(self.recommended_recovery_tools),
            "retryable": True,
        }
