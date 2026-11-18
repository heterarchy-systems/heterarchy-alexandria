"""Compose Obsidian owners sharing a canonical source and mutation lane."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass

from app.memory.application.retrieval.obsidian_exact_selector_resolver import (
    ObsidianExactSelectorResolver,
)
from app.obsidian.application.service.notes.obsidian_canonical_identity_service import (
    ObsidianCanonicalIdentityService,
)
from app.obsidian.application.service.notes.obsidian_context_lifecycle_service import (
    ObsidianContextLifecycleService,
)
from app.obsidian.application.service.notes.obsidian_index_error_repair_service import (
    ObsidianIndexErrorRepairService,
)
from app.obsidian.application.service.notes.obsidian_legacy_metadata_repair_service import (
    ObsidianLegacyMetadataRepairService,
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
from app.operations.application.recovery.execution.recovery_run_contracts import (
    ObsidianRecoverySources,
)
from app.operations.application.skill_contract.skill_publication_policy import (
    SkillPublicationPolicy,
)
from app.shared.application.index_maintenance_coordinator import (
    IndexMaintenanceCoordinator,
)
from app.shared.exceptions.obsidian_exceptions import ObsidianValidationError


@dataclass(frozen=True, slots=True)
class ObsidianRuntime:
    """Source owners sharing index capabilities, live config and mutation lane."""

    notes: ObsidianNoteService
    context_lifecycle: ObsidianContextLifecycleService
    vault: ObsidianVaultLifecycleService
    inventory: ObsidianVaultInventoryService
    moves: ObsidianVaultMoveService
    index_errors: ObsidianIndexErrorRepairService
    legacy_metadata: ObsidianLegacyMetadataRepairService


def create_obsidian_runtime(
    repository: ObsidianIndexRepositories,
    vault_path: str | None = None,
    alexandria_root: str = "Alexandria",
    vault_config_store: ObsidianVaultConfigStore | None = None,
    context_reindex_hook: Callable[[Sequence[str] | None], Awaitable[None]]
    | None = None,
    embedding_fingerprint_key: str | None = None,
    index_maintenance_coordinator: IndexMaintenanceCoordinator | None = None,
    skill_publication_policy: SkillPublicationPolicy | None = None,
) -> ObsidianRuntime:
    """Assemble source owners before publishing any cyclic lifecycle callbacks.

    Args:
            repository: Index capabilities in the caller's current session.
        vault_path: Vault location used when no shared configuration store is given.
        alexandria_root: Managed folder for a newly composed configuration store.
        vault_config_store: Mutable location authority shared by all source owners.
        context_reindex_hook: Optional follow-up Context embedding recovery hook.
        embedding_fingerprint_key: Active compile embedding identity.
        index_maintenance_coordinator: Shared task-owned mutation admission lane.
        skill_publication_policy: Active Skill publication admission policy.

    Returns:
        Fully bound source owners with live configuration and late lifecycle hooks.
    """
    if vault_config_store is None:
        if vault_path is None:
            raise ObsidianValidationError("vault_path is required")
        vault_config_store = ObsidianVaultConfigStore(
            default_vault_path=vault_path,
            default_alexandria_root=alexandria_root,
            config_path=None,
        )
    coordinator = index_maintenance_coordinator or IndexMaintenanceCoordinator()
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
        """Resolve the current lifecycle callback when reconciliation is required.

        Args:
            superseded_context_id: Canonical Context being replaced.
            replacement_context_id: Canonical replacement Context.
        """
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
        skill_publication_policy=skill_publication_policy,
    )
    context_lifecycle = ObsidianContextLifecycleService(
        repository=repository,
        vault_config_store=vault_config_store,
        read_note=notes.reader.read_note,
    )
    vault = ObsidianVaultLifecycleService(
        repository=repository,
        vault_config_store=vault_config_store,
        save_note=notes.save_note,
        read_note_by_path=notes.reader.read_note_by_path,
        note_id_from_existing_file=notes.write_target_resolver.note_id_from_existing_file,
        mark_context_superseded=mark_context_superseded,
        context_reindex_hook=context_reindex_hook,
        index_maintenance_coordinator=coordinator,
        embedding_fingerprint_key=embedding_fingerprint_key,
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
            skill_publication_policy=skill_publication_policy,
            index_maintenance_coordinator=coordinator,
        ),
        index_errors=ObsidianIndexErrorRepairService(
            repository=repository.errors,
            vault_config_store=vault_config_store,
            reindex=vault.reindex,
            status=vault.status,
        ),
        legacy_metadata=ObsidianLegacyMetadataRepairService(
            vault_config_store=vault_config_store,
            reindex=vault.reindex,
        ),
    )


def create_obsidian_recovery_sources(
    obsidian_runtime: ObsidianRuntime,
) -> ObsidianRecoverySources:
    """Select recovery capabilities from one resolved source graph.

    Args:
        obsidian_runtime: Fresh graph resolved inside the recovery session.

    Returns:
        Source, verification and integrity owners with shared configuration.
    """
    return ObsidianRecoverySources(
        vault=obsidian_runtime.vault,
        reader=obsidian_runtime.notes.reader,
        search=obsidian_runtime.notes,
        revalidation=obsidian_runtime.notes.revalidation,
        data_integrity=obsidian_runtime.inventory,
    )


def create_obsidian_canonical_identity_service(
    obsidian_runtime: ObsidianRuntime,
    vault_config_store: ObsidianVaultConfigStore,
) -> ObsidianCanonicalIdentityService:
    """Bind identity reads and inventory from one resolved source graph.

    Args:
        obsidian_runtime: Graph sharing the canonical repository and source owners.
        vault_config_store: Live managed-root configuration authority.

    Returns:
        Identity resolver using the graph's actual reader and inventory.
    """
    return ObsidianCanonicalIdentityService(
        reader=obsidian_runtime.notes.reader,
        inventory=obsidian_runtime.inventory,
        vault_config_store=vault_config_store,
    )


def create_obsidian_exact_selector_resolver(
    obsidian_runtime: ObsidianRuntime,
    canonical_identity_service: ObsidianCanonicalIdentityService,
) -> ObsidianExactSelectorResolver:
    """Bind exact reads and current vault location from one source graph.

    Args:
        obsidian_runtime: Fresh graph providing the exact reader and vault owner.
        canonical_identity_service: Existing logical identity resolver.

    Returns:
        Exact selector resolver with explicit read and location authorities.
    """
    return ObsidianExactSelectorResolver(
        reader=obsidian_runtime.notes.reader,
        vault=obsidian_runtime.vault,
        canonical_identity_service=canonical_identity_service,
    )
