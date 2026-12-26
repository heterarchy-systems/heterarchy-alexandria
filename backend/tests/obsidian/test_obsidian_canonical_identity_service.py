"""Canonical path and logical report identity resolver tests."""

from __future__ import annotations

import os
from pathlib import Path

import anyio
from tests.contract_builder import build
from tests.obsidian.note_seed import save_note
from tests.obsidian.runtime_fixture import create_test_obsidian_runtime

from app.obsidian.application.service.notes.obsidian_canonical_identity_service import (
    ObsidianCanonicalIdentityService,
)
from app.obsidian.domain.contracts.obsidian_contracts import ObsidianSaveNote
from app.obsidian.domain.contracts.obsidian_logical_identity import (
    ObsidianLogicalIdentity,
)
from app.obsidian.domain.event_enum.obsidian_enums import AlexandriaNoteType
from app.obsidian.infrastructure.models import (
    obsidian_index_models as _obsidian_index_models,
)
from app.obsidian.infrastructure.obsidian_vault_config_store import (
    ObsidianVaultConfigStore,
)
from app.obsidian.infrastructure.repositories.obsidian_index_repository import (
    create_obsidian_index_repositories,
)
from app.shared.infrastructure.database import Database

_OBSIDIAN_MODELS_LOADED = _obsidian_index_models


def test_canonical_identity_resolves_declared_report_alias_and_exact_path(
    tmp_path: Path,
) -> None:
    """Resolver should use canonical frontmatter aliases instead of hardcoded names."""

    async def scenario() -> None:
        database = Database(
            database_url=os.environ["DATABASE_URL"],
        )
        session = database.session()
        try:
            repository = create_obsidian_index_repositories(session=session)
            store = ObsidianVaultConfigStore(
                default_vault_path=str(tmp_path / "vault"),
                default_alexandria_root="Alexandria",
                config_path=None,
            )
            obsidian = create_test_obsidian_runtime(
                repository=repository,
                vault_config_store=store,
            )
            service = ObsidianCanonicalIdentityService(
                reader=obsidian.notes.reader,
                inventory=obsidian.inventory,
                vault_config_store=store,
            )
            note = await save_note(
                obsidian.notes,
                build(
                    ObsidianSaveNote,
                    title="Ripple Morning Read XRP 2026-08-03",
                    body="# Ripple Morning Read\n",
                    alexandria_type=AlexandriaNoteType.CONTEXT,
                    note_id="ctx-ripple-morning-read",
                    relative_path=(
                        "Alexandria/Contexts/Projects/Crypto Intelligence Trader/"
                        "Daily/2026/08/Ripple Morning Read/XRP/"
                        "Ripple Morning Read XRP 2026-08-03.md"
                    ),
                    project="Crypto Intelligence Trader",
                    frontmatter={
                        "scope": "PROJECT",
                        "report_family": "Ripple Morning Read",
                        "report_aliases": ["XRP Morning Read"],
                        "date": "2026-08-03",
                        "entity": "XRP",
                    },
                ),
            )

            resolved = await service.resolve_logical_identity(
                ObsidianLogicalIdentity(
                    project="Crypto Intelligence Trader",
                    report="XRP Morning Read",
                    date="2026-08-03",
                    entity="XRP",
                )
            )
            generated = await service.resolve_logical_identity(
                ObsidianLogicalIdentity(
                    project="Crypto Intelligence Trader",
                    report="Ethereum Morning Read",
                    date="2026-08-04",
                    entity="Ethereum",
                )
            )
        finally:
            await session.close()
            await database.shutdown()

        assert resolved.resolution == "EXISTING_CANONICAL_FAMILY"
        assert resolved.canonical_report_family == "Ripple Morning Read"
        assert resolved.canonical_path == note.relative_path
        assert resolved.existing_note_id == note.note_id
        assert resolved.aliases == ("XRP Morning Read",)
        assert generated.resolution == "NEW_CANONICAL_IDENTITY"
        assert generated.canonical_path == (
            "Alexandria/Contexts/Projects/Crypto Intelligence Trader/Daily/2026/08/"
            "Crypto Intelligence Trader Ethereum Morning Read Ethereum 2026-08-04.md"
        )

    anyio.run(scenario)


def test_canonical_identity_matches_frontmatter_not_inventory_search_fields(
    tmp_path: Path,
) -> None:
    """Exact identity matching must inspect canonical frontmatter on every note."""

    async def scenario() -> None:
        database = Database(
            database_url=os.environ["DATABASE_URL"],
        )
        session = database.session()
        try:
            repository = create_obsidian_index_repositories(session=session)
            store = ObsidianVaultConfigStore(
                default_vault_path=str(tmp_path / "vault"),
                default_alexandria_root="Alexandria",
                config_path=None,
            )
            obsidian = create_test_obsidian_runtime(
                repository=repository,
                vault_config_store=store,
            )
            existing = await save_note(
                obsidian.notes,
                build(
                    ObsidianSaveNote,
                    title="Opaque Record",
                    body="# Opaque Record\n",
                    alexandria_type=AlexandriaNoteType.CONTEXT,
                    relative_path="Alexandria/Contexts/opaque-record.md",
                    project="Crypto Intelligence Trader",
                    frontmatter={
                        "scope": "PROJECT",
                        "report_family": "Morning Read",
                        "date": "2026-08-03",
                        "entity": "Ethereum",
                        "edition": "asia",
                    },
                ),
            )
            result = await ObsidianCanonicalIdentityService(
                reader=obsidian.notes.reader,
                inventory=obsidian.inventory,
                vault_config_store=store,
            ).resolve_logical_identity(
                ObsidianLogicalIdentity(
                    project="Crypto Intelligence Trader",
                    report="Morning Read",
                    date="2026-08-03",
                    entity="Ethereum",
                    edition="asia",
                )
            )
        finally:
            await session.close()
            await database.shutdown()

        assert result.resolution == "EXISTING_CANONICAL_FAMILY"
        assert result.existing_note_id == existing.note_id
        assert result.canonical_path == existing.relative_path

    anyio.run(scenario)


def test_canonical_identity_uses_postgres_fast_path_and_falls_back_for_unindexed_disk_note(
    tmp_path: Path,
) -> None:
    """PostgreSQL fast-path skips disk scans when consistent and falls back on disk drift."""

    async def scenario() -> None:
        database = Database(
            database_url=os.environ["DATABASE_URL"],
        )
        session = database.session()
        vault_dir = tmp_path / "fast-path-vault"
        try:
            repository = create_obsidian_index_repositories(session=session)
            store = ObsidianVaultConfigStore(
                default_vault_path=str(vault_dir),
                default_alexandria_root="Alexandria",
                config_path=None,
            )
            obsidian = create_test_obsidian_runtime(
                repository=repository,
                vault_config_store=store,
            )
            indexed = await save_note(
                obsidian.notes,
                build(
                    ObsidianSaveNote,
                    title="Indexed Morning Read",
                    body="# Indexed\n",
                    alexandria_type=AlexandriaNoteType.CONTEXT,
                    note_id="ctx-fast-path-indexed",
                    relative_path=(
                        "Alexandria/Contexts/Projects/FastProject/Daily/2026/08/"
                        "FastProject Morning Read BTC 2026-08-03.md"
                    ),
                    project="FastProject",
                    frontmatter={
                        "scope": "PROJECT",
                        "report_family": "Morning Read",
                        "date": "2026-08-03",
                        "entity": "BTC",
                    },
                ),
            )
            await session.commit()

            snapshot_calls = 0
            original_snapshot = obsidian.inventory.source_snapshot

            async def counted_snapshot(max_notes: int):
                nonlocal snapshot_calls
                snapshot_calls += 1
                return await original_snapshot(max_notes)

            obsidian.inventory.source_snapshot = counted_snapshot  # type: ignore[method-assign]
            service = ObsidianCanonicalIdentityService(
                reader=obsidian.notes.reader,
                inventory=obsidian.inventory,
                vault_config_store=store,
            )

            fast_existing = await service.resolve_logical_identity(
                ObsidianLogicalIdentity(
                    project="FastProject",
                    report="Morning Read",
                    date="2026-08-03",
                    entity="BTC",
                )
            )
            fast_new = await service.resolve_logical_identity(
                ObsidianLogicalIdentity(
                    project="FastProject",
                    report="Morning Read",
                    date="2026-08-04",
                    entity="ETH",
                )
            )
            assert snapshot_calls == 0
            assert fast_existing.resolution == "EXISTING_CANONICAL_FAMILY"
            assert fast_existing.existing_note_id == indexed.note_id
            assert fast_new.resolution == "NEW_CANONICAL_IDENTITY"

            # Write an unindexed external note directly at fast_new.canonical_path.
            unindexed_file = vault_dir / fast_new.canonical_path
            unindexed_file.parent.mkdir(parents=True, exist_ok=True)
            unindexed_file.write_text(
                "---\n"
                "id: ctx-unindexed-external\n"
                "alexandria_type: context\n"
                "title: External ETH Morning Read\n"
                "status: active\n"
                "project: FastProject\n"
                "scope: PROJECT\n"
                "report_family: Morning Read\n"
                "date: '2026-08-04'\n"
                "entity: ETH\n"
                "---\n\n"
                "# External Unindexed\n",
                encoding="utf-8",
            )

            fallback_unindexed = await service.resolve_logical_identity(
                ObsidianLogicalIdentity(
                    project="FastProject",
                    report="Morning Read",
                    date="2026-08-04",
                    entity="ETH",
                )
            )
            assert snapshot_calls == 1
            assert fallback_unindexed.resolution == "EXISTING_CANONICAL_FAMILY"
            assert fallback_unindexed.existing_note_id == "ctx-unindexed-external"
            assert fallback_unindexed.canonical_path == fast_new.canonical_path

            # Removing the indexed note file on disk must also fall back to snapshot.
            (vault_dir / indexed.relative_path).unlink()
            fallback_deleted = await service.resolve_logical_identity(
                ObsidianLogicalIdentity(
                    project="FastProject",
                    report="Morning Read",
                    date="2026-08-03",
                    entity="BTC",
                )
            )
            assert snapshot_calls == 2
            assert fallback_deleted.resolution == "NEW_CANONICAL_IDENTITY"
        finally:
            await session.close()
            await database.shutdown()

    anyio.run(scenario)
