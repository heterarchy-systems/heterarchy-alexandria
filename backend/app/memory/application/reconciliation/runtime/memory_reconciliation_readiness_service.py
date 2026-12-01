"""Read-only application service for memory reconciliation diagnostics."""

from __future__ import annotations

from app.memory.application.reconciliation.runtime.memory_reconciliation_readiness_ports import (
    MemoryReconciliationReadinessPort,
)
from app.memory.domain.entities.memory_reconciliation_diagnostics import (
    MemoryReconciliationDiagnostics,
)
from app.memory.domain.repositories.reconciliation.memory_reconciliation_readiness_repository import (
    IMemoryReconciliationReadinessRepository,
)


class MemoryReconciliationReadinessService(MemoryReconciliationReadinessPort):
    """Expose reconciliation SQL metrics as operational diagnostics."""

    def __init__(
        self,
        repository: IMemoryReconciliationReadinessRepository,
    ) -> None:
        """Initialize MemoryReconciliationReadinessService state and dependencies.

        Args:
            repository: Reconciliation readiness metrics reader.
        """
        self._repository = repository

    async def snapshot(self) -> MemoryReconciliationDiagnostics:
        """Return read-only reconciliation diagnostics without changing state.

        Returns:
            MemoryReconciliationDiagnostics: Operation result.
        """
        return await self._repository.snapshot()
