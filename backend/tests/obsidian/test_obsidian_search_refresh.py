"""Obsidian search refresh behavior contracts."""

from __future__ import annotations

from dataclasses import replace

import anyio
from sqlalchemy.ext.asyncio import AsyncSession
from tests.in_process_index_lock import create_test_index_maintenance_coordinator

from app.obsidian.application.service.notes.obsidian_note_service import (
    ObsidianNoteService,
)
from app.obsidian.application.service.vault.obsidian_vault_inventory_service import (
    ObsidianVaultInventoryService,
)
from app.obsidian.domain.contracts.obsidian_contracts import ObsidianSearchQuery
from app.obsidian.domain.entities.obsidian_note import (
    ObsidianReindexResult,
    ObsidianSearchHit,
)
from app.obsidian.domain.policies.obsidian_source_scan_policy import (
    DEFAULT_SOURCE_SCAN_LIMIT,
)
from app.obsidian.domain.repositories.index import IObsidianIndexSearchRepository
from app.obsidian.infrastructure.obsidian_vault_config_store import (
    ObsidianVaultConfigStore,
)
from app.obsidian.infrastructure.repositories.obsidian_index_repository import (
    create_obsidian_index_repositories,
)
from app.platform.composition.operations import noop_chunk_mutation_hook


class _SearchRepository(IObsidianIndexSearchRepository):
    def __init__(self) -> None:
        self.search_calls = 0

    async def search(self, query: ObsidianSearchQuery) -> list[ObsidianSearchHit]:
        del query
        self.search_calls += 1
        return []


def test_search_uses_existing_index_unless_refresh_is_explicit(tmp_path) -> None:
    """Ordinary search must not turn into a full vault scan by default."""
    repository = _SearchRepository()
    session = AsyncSession()
    repositories = replace(
        create_obsidian_index_repositories(session=session),
        search=repository,
    )
    reindex_calls = 0

    async def reindex() -> ObsidianReindexResult:
        nonlocal reindex_calls
        reindex_calls += 1
        return ObsidianReindexResult(
            files_seen=0,
            files_indexed=0,
            files_skipped=0,
            stale_marked=0,
            plan_fingerprint=None,
            policy_version=None,
        )

    async def mark_context_superseded(**_: str) -> None:
        return None

    vault_config_store = ObsidianVaultConfigStore(
        default_vault_path=str(tmp_path / "vault"),
        default_alexandria_root="Alexandria",
        config_path=None,
    )
    service = ObsidianNoteService(
        repository=repositories,
        vault_config_store=vault_config_store,
        reindex=reindex,
        mark_context_superseded=mark_context_superseded,
        index_maintenance_coordinator=create_test_index_maintenance_coordinator(),
        on_chunks_mutated=noop_chunk_mutation_hook,
        source_snapshot=ObsidianVaultInventoryService(
            vault_config_store
        ).source_snapshot,
        source_scan_limit=DEFAULT_SOURCE_SCAN_LIMIT,
    )

    async def scenario() -> None:
        try:
            query = ObsidianSearchQuery(
                query="graph", alexandria_type=None, project=None
            )
            await service.search(query)
            await service.search(query, refresh=True)
        finally:
            await session.close()

    anyio.run(scenario)

    assert reindex_calls == 1
    assert repository.search_calls == 2
