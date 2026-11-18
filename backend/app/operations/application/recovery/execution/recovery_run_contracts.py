"""Service protocols required by operational recovery execution."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Protocol

from app.memory.application.contexts.records.context_service_ports import (
    ContextRecoveryPort,
)
from app.obsidian.application.service.obsidian_service_ports import (
    ObsidianDataIntegrityPort,
    ObsidianReadPort,
    ObsidianRecoveryPort,
    ObsidianRevalidationPort,
    ObsidianSearchPort,
)
from app.shared.types.extra_types import JSONObject

type RecoveryDiagnosticCallback = Callable[[], Awaitable[JSONObject]]


# protocol-contract: structural-seam
class EmbeddingRecoveryCallback(Protocol):
    """Bounded embedding recovery callback with explicit parameter names."""

    async def __call__(
        self,
        context: ContextRecoveryPort,
        batch_size: int,
        max_batches: int,
    ) -> JSONObject:
        """Run embedding recovery using the configured bounded batch owner.

        Args:
            context: Current Context reindex capability in the active session.
            batch_size: Maximum records processed per batch.
            max_batches: Maximum batches processed by this operation.

        Returns:
            Serialized recovery evidence from the callback owner.
        """


@dataclass(frozen=True, slots=True)
class ObsidianRecoverySources:
    """Fresh-session source owners used by recovery planning and execution."""

    vault: ObsidianRecoveryPort
    reader: ObsidianReadPort
    search: ObsidianSearchPort
    revalidation: ObsidianRevalidationPort
    data_integrity: ObsidianDataIntegrityPort | None


@dataclass(frozen=True, slots=True)
class RecoveryCallbacks:
    """Composition-owned bindings to existing bounded recovery capabilities."""

    embedding: EmbeddingRecoveryCallback
    graph: RecoveryDiagnosticCallback
    links: RecoveryDiagnosticCallback
    dlq: RecoveryDiagnosticCallback
    current: RecoveryDiagnosticCallback
    embedding_batch_size: int
    embedding_max_batches: int


type ContextRecoveryPortFactory = Callable[
    [], ContextRecoveryPort | Awaitable[ContextRecoveryPort]
]
type ObsidianRecoverySourcesFactory = Callable[
    [], ObsidianRecoverySources | Awaitable[ObsidianRecoverySources]
]


async def resolve_recovery_service[RecoveryServiceT](
    factory: Callable[[], RecoveryServiceT | Awaitable[RecoveryServiceT]],
) -> RecoveryServiceT:
    """Resolve a synchronous or asynchronous recovery service provider.

    Args:
        factory: Provider that constructs the service in the active DB session.

    Returns:
        Resolved recovery service instance.
    """
    candidate = factory()
    if isinstance(candidate, Awaitable):
        return await candidate
    return candidate
