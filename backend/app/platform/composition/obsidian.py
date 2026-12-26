"""Compose Obsidian owners sharing a canonical source and mutation lane."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from app.memory.application.retrieval.obsidian_exact_selector_resolver import (
    ObsidianExactSelectorResolver,
)
from app.memory.infrastructure.repositories.contexts.obsidian.obsidian_revision_store import (
    ObsidianRevisionStore,
)
from app.obsidian.application.service.notes.obsidian_canonical_identity_service import (
    ObsidianCanonicalIdentityService,
)
from app.obsidian.application.service.notes.obsidian_context_lifecycle_service import (
    ObsidianContextLifecycleService,
)
from app.obsidian.application.service.notes.obsidian_note_service import (
    ObsidianNoteService,
)
from app.obsidian.application.service.vault.obsidian_vault_inventory_service import (
    ObsidianVaultInventoryService,
)
from app.obsidian.application.service.vault.obsidian_vault_move_service import (
    ObsidianVaultMoveService,
)
from app.obsidian.application.vault.vault_lifecycle_service import (
    ObsidianVaultLifecycleService,
)
from app.obsidian.application.vault.vault_reindex import (
    EmbeddingFingerprintPolicy,
)
from app.obsidian.domain.entities.obsidian_note import ObsidianReindexResult
from app.obsidian.domain.policies.obsidian_source_scan_policy import (
    DEFAULT_SOURCE_SCAN_LIMIT,
)
from app.obsidian.domain.repositories.index import (
    ObsidianIndexRepositories,
)
from app.obsidian.infrastructure.obsidian_vault_config_store import (
    ObsidianVaultConfigStore,
)
from app.shared.application.index_maintenance_coordinator import (
    IndexMaintenanceCoordinator,
)


@dataclass(frozen=True, slots=True)
class ObsidianRuntime:
    """Source owners sharing index capabilities, live config and mutation lane."""

    notes: ObsidianNoteService
    context_lifecycle: ObsidianContextLifecycleService
    vault: ObsidianVaultLifecycleService
    inventory: ObsidianVaultInventoryService
    moves: ObsidianVaultMoveService


def create_obsidian_runtime(
    repository: ObsidianIndexRepositories,
    index_maintenance_coordinator: IndexMaintenanceCoordinator,
    embedding_fingerprint_policy: EmbeddingFingerprintPolicy,
    on_chunks_mutated: Callable[[], Awaitable[None]],
    vault_config_store: ObsidianVaultConfigStore,
    context_reindex_hook: Callable[[], Awaitable[None]] | None,
) -> ObsidianRuntime:
    """Assemble source owners before publishing any cyclic lifecycle callbacks.

    Args:
        index_maintenance_coordinator: Required shared task-owned mutation admission lane.
        embedding_fingerprint_policy: Explicit active embedding fingerprint or disabled policy.
        on_chunks_mutated: Required hook invoked after chunk mutations (pass explicit no-op if disabled).
        vault_config_store: Required mutable location authority shared by all source owners.
        context_reindex_hook: Explicit follow-up Context embedding recovery hook, or None when disabled.

    Returns:
        Fully bound source owners with live configuration and late lifecycle hooks.
    """
    coordinator = index_maintenance_coordinator
    inventory = ObsidianVaultInventoryService(vault_config_store=vault_config_store)
    vault: ObsidianVaultLifecycleService
    context_lifecycle: ObsidianContextLifecycleService

    async def reindex() -> ObsidianReindexResult:
        """Enter the shared vault's current reindex operation.

        Returns:
            Reindex result from the fully composed vault lifecycle owner.
        """
        return await vault.reindex()

    async def mark_context_superseded(
        superseded_context_id: str,
        replacement_context_id: str,
    ) -> None:
        """Resolve the current lifecycle callback when reconciliation is required."""
        await context_lifecycle.mark_superseded(
            superseded_context_id=superseded_context_id,
            replacement_context_id=replacement_context_id,
        )

    notes = ObsidianNoteService(
        repository=repository,
        vault_config_store=vault_config_store,
        reindex=reindex,
        mark_context_superseded=mark_context_superseded,
        index_maintenance_coordinator=coordinator,
        source_snapshot=inventory.source_snapshot,
        source_scan_limit=DEFAULT_SOURCE_SCAN_LIMIT,
        on_chunks_mutated=on_chunks_mutated,
    )
    context_lifecycle = ObsidianContextLifecycleService(
        repository=repository,
        vault_config_store=vault_config_store,
    )
    vault = ObsidianVaultLifecycleService(
        repository=repository,
        vault_config_store=vault_config_store,
        note_id_from_existing_file=notes.write_target_resolver.note_id_from_existing_file,
        mark_context_superseded=mark_context_superseded,
        context_reindex_hook=context_reindex_hook,
        index_maintenance_coordinator=coordinator,
        embedding_fingerprint_policy=embedding_fingerprint_policy,
    )
    return ObsidianRuntime(
        notes=notes,
        context_lifecycle=context_lifecycle,
        vault=vault,
        inventory=inventory,
        moves=ObsidianVaultMoveService(
            vault_config_store=vault_config_store,
            reindex=vault.reindex,
            search=notes.search,
            index_maintenance_coordinator=coordinator,
            on_chunks_mutated=on_chunks_mutated,
        ),
    )


def create_obsidian_canonical_identity_service(
    obsidian_runtime: ObsidianRuntime,
    vault_config_store: ObsidianVaultConfigStore,
) -> ObsidianCanonicalIdentityService:
    """Bind identity reads and inventory from one resolved source graph.

    Args:
        obsidian_runtime: Graph sharing the canonical repository and source owners.
    """
    return ObsidianCanonicalIdentityService(
        reader=obsidian_runtime.notes.reader,
        inventory=obsidian_runtime.inventory,
        vault_config_store=vault_config_store,
    )


def create_obsidian_exact_selector_resolver(
    obsidian_runtime: ObsidianRuntime,
    canonical_identity_service: ObsidianCanonicalIdentityService,
    revisions: ObsidianRevisionStore,
) -> ObsidianExactSelectorResolver:
    """Bind exact reads and current vault location from one source graph.

    Args:
        obsidian_runtime: Fresh graph providing the exact reader and vault owner.
    """
    return ObsidianExactSelectorResolver(
        reader=obsidian_runtime.notes.reader,
        vault=obsidian_runtime.vault,
        canonical_identity_service=canonical_identity_service,
        revision_at=revisions.at,
    )
