"""Canonical Obsidian note mutation and index write-through service."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from functools import partial

from app.obsidian.application.notes.reading.obsidian_note_readback import (
    ObsidianNoteReadback,
)
from app.obsidian.application.notes.reading.obsidian_note_reader import (
    ObsidianNoteReader,
)
from app.obsidian.application.notes.writing.obsidian_note_body_patch import (
    ObsidianNoteBodyPatcher,
)
from app.obsidian.application.notes.writing.obsidian_note_persistence import (
    record_index_error_best_effort,
)
from app.obsidian.application.notes.writing.obsidian_note_repair import (
    ObsidianNoteRepair,
)
from app.obsidian.application.notes.writing.obsidian_note_writer import (
    ObsidianNoteWriter,
)
from app.obsidian.application.service.notes.obsidian_note_service_contracts import (
    ObsidianNoteSupersedeHook,
)
from app.obsidian.application.service.notes.obsidian_write_target_resolver import (
    ObsidianWriteTargetResolver,
)
from app.obsidian.application.service.obsidian_service_ports import ObsidianSearchPort
from app.obsidian.domain.contracts.obsidian_contracts import (
    ObsidianSearchQuery,
    ObsidianWriteNote,
)
from app.obsidian.domain.entities.obsidian_note import (
    ObsidianNoteWriteResult,
    ObsidianReindexResult,
    ObsidianSearchHit,
    ObsidianVaultSourceSnapshot,
)
from app.obsidian.domain.event_enum.obsidian_enums import (
    ObsidianIndexStatus,
    ObsidianWriteMode,
    ObsidianWriteOperation,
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


class ObsidianNoteService(ObsidianSearchPort):
    """Own note mutations, Markdown persistence, and index write-through."""

    def __init__(
        self,
        repository: ObsidianIndexRepositories,
        vault_config_store: ObsidianVaultConfigStore,
        reindex: Callable[[], Awaitable[ObsidianReindexResult]],
        mark_context_superseded: ObsidianNoteSupersedeHook,
        index_maintenance_coordinator: IndexMaintenanceCoordinator,
        source_snapshot: Callable[[int, str], Awaitable[ObsidianVaultSourceSnapshot]],
        source_scan_limit: int,
        on_chunks_mutated: Callable[[], Awaitable[None]],
    ) -> None:
        """Create the canonical note service.

        Args:
            source_snapshot: Source-owned bounded Markdown snapshot callback.
            on_chunks_mutated: Required hook invoked after chunk mutations.
        """
        self._repository = repository
        self._vault_config_store = vault_config_store
        self._reindex = reindex
        self._mark_context_superseded = mark_context_superseded
        self._index_maintenance_coordinator = index_maintenance_coordinator
        self._on_chunks_mutated = on_chunks_mutated
        self._reader = ObsidianNoteReader(
            repository=repository.notes,
            vault_config_store=vault_config_store,
            source_snapshot=source_snapshot,
            source_scan_limit=source_scan_limit,
        )
        self._readback = ObsidianNoteReadback(
            repository=repository.notes, vault_config_store=vault_config_store
        )
        self._record_index_error = partial(
            record_index_error_best_effort,
            repository=repository.errors,
        )
        self._write_target_resolver = ObsidianWriteTargetResolver(
            repository=repository.notes,
            vault_config_store=vault_config_store,
            reindex=reindex,
        )
        self._writer = ObsidianNoteWriter(
            repository=repository,
            vault_config_store=vault_config_store,
            write_target_resolver=self._write_target_resolver,
            mark_context_superseded=self._mark_context_superseded,
            record_index_error=self._record_index_error,
        )
        self._repairer = ObsidianNoteRepair(
            repository=repository.writes,
            vault_config_store=vault_config_store,
            index_maintenance_coordinator=index_maintenance_coordinator,
            record_index_error=self._record_index_error,
            on_chunks_mutated=on_chunks_mutated,
        )
        self._body_patcher = ObsidianNoteBodyPatcher(
            repository=repository.writes,
            vault_config_store=vault_config_store,
            index_maintenance_coordinator=index_maintenance_coordinator,
            record_index_error=self._record_index_error,
            on_chunks_mutated=on_chunks_mutated,
        )

    @property
    def reader(self) -> ObsidianNoteReader:
        """Return the composition-owned Markdown source reader.

        Returns:
            Reader sharing this service's repository and Vault configuration.
        """
        return self._reader

    @property
    def readback(self) -> ObsidianNoteReadback:
        """Return the composition-owned indexed-readback verifier.

        Returns:
            Readback verifier sharing the repository and Vault configuration.
        """
        return self._readback

    @property
    def repairer(self) -> ObsidianNoteRepair:
        """Return the composition-owned raw and frontmatter repair service.

        Returns:
            Repair service sharing this service's write lane.
        """
        return self._repairer

    @property
    def body_patcher(self) -> ObsidianNoteBodyPatcher:
        """Return the composition-owned bounded body patcher.

        Returns:
            Body patch service sharing this service's write lane.
        """
        return self._body_patcher

    @property
    def write_target_resolver(self) -> ObsidianWriteTargetResolver:
        """Return the shared path and identity resolver.

        Returns:
            Resolver shared by write orchestration and lifecycle callbacks.
        """
        return self._write_target_resolver

    async def search(
        self,
        query: ObsidianSearchQuery,
        refresh: bool = False,
    ) -> list[ObsidianSearchHit]:
        """Search Obsidian notes through the PostgreSQL index.

        Args:
            refresh: Whether to re-scan the vault before querying.
        """
        if refresh:
            await self._reindex()
        return await self._repository.search.search(query)

    async def write_note(
        self,
        command: ObsidianWriteNote,
    ) -> ObsidianNoteWriteResult:
        """Execute an explicit create, update, or upsert without identity guessing."""
        async with self._index_maintenance_coordinator.operation(
            name="obsidian_explicit_note_write", wait=True
        ):
            (
                payload,
                existing,
                expected_operation,
            ) = await self._write_target_resolver.resolve(command)
            commit = await self._writer.save_note_serialized(
                payload=payload,
                existing_note=existing,
                frontmatter_mode=command.frontmatter_mode,
                require_cas_on_existing=command.write_mode is ObsidianWriteMode.UPDATE,
            )
            note, mutated, source_hash = (
                commit.note,
                commit.mutated,
                commit.source_hash,
            )
        if mutated:
            await self._on_chunks_mutated()
        operation = expected_operation if mutated else ObsidianWriteOperation.UNCHANGED
        return ObsidianNoteWriteResult(
            operation=operation,
            write_mode=command.write_mode,
            match_by=command.match_by,
            note=note,
            storage_status="stored" if mutated else "unchanged",
            metadata_status=note.index_status.value,
            fts_status="indexed"
            if note.index_status is ObsidianIndexStatus.INDEXED
            else "unknown",
            graph_edge_index_status="indexed"
            if note.index_status is ObsidianIndexStatus.INDEXED
            else "unknown",
            graph_projection_status="stale" if mutated else "unknown",
            reindex_required=mutated,
            warnings=(),
            source_hash=source_hash,
        )
