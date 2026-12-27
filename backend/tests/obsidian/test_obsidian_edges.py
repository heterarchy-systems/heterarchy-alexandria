"""Obsidian edge index and related-note retrieval behavior tests."""

from __future__ import annotations

import os
from pathlib import Path

import anyio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from tests.contract_builder import build
from tests.obsidian.note_seed import save_note
from tests.obsidian.runtime_fixture import create_test_obsidian_runtime

from app.obsidian.domain.contracts.obsidian_contracts import ObsidianSaveNote
from app.obsidian.domain.event_enum.obsidian_enums import AlexandriaNoteType
from app.obsidian.infrastructure.models import (
    obsidian_index_models as _obsidian_index_models,
)
from app.obsidian.infrastructure.models.obsidian_index_models import ObsidianEdgeORM
from app.obsidian.infrastructure.repositories.obsidian_index_repository import (
    create_obsidian_index_repositories,
)
from app.platform.composition.obsidian import ObsidianRuntime
from app.shared.infrastructure.database import Database

_OBSIDIAN_MODELS_LOADED = _obsidian_index_models


def _database_url() -> str:
    return os.environ["DATABASE_URL"]


async def _services(
    tmp_path: Path,
) -> tuple[Database, AsyncSession, ObsidianRuntime]:
    database = Database(database_url=_database_url())
    session = database.session()
    repository = create_obsidian_index_repositories(session=session)
    obsidian = create_test_obsidian_runtime(
        repository=repository,
        vault_path=str(tmp_path / "vault"),
    )
    return database, session, obsidian


def test_reindex_resolves_relative_wikilinks_from_source_folder(
    tmp_path: Path,
) -> None:
    """Relative wikilinks should resolve against the source note folder."""

    async def scenario() -> list[tuple[str, str]]:
        database, session, obsidian = await _services(tmp_path)
        root = tmp_path / "vault" / "Alexandria"
        source_path = root / "A Source.md"
        target_path = root / "Z Target.md"
        source_path.parent.mkdir(parents=True, exist_ok=True)
        target_path.parent.mkdir(parents=True, exist_ok=True)
        source_path.write_text(
            "---\n"
            "alexandria_type: context\n"
            "id: ctx_a_source\n"
            "title: Source\n"
            "status: active\n"
            "---\n"
            "# Source\n\nSee [[Z Target]].\n",
            encoding="utf-8",
        )
        target_path.write_text(
            "---\n"
            "alexandria_type: context\n"
            "id: ctx_z_target\n"
            "title: Target\n"
            "status: active\n"
            "---\n"
            "# Target\n",
            encoding="utf-8",
        )
        try:
            await obsidian.vault.reindex()
            rows = await session.execute(
                select(ObsidianEdgeORM.target_path, ObsidianEdgeORM.target_note_id)
            )
            indexed_edges = [(path, note_id or "") for path, note_id in rows.all()]
        finally:
            await session.close()
            await database.shutdown()
        return indexed_edges

    indexed_edges = anyio.run(scenario)

    assert indexed_edges == [("Alexandria/Z Target.md", "ctx_z_target")]


def test_postgres_edge_source_cache_persists_and_replaces_stale_source_edges(
    tmp_path: Path,
) -> None:
    """Saved edge rows should survive reopen and disappear after source replacement."""

    async def scenario() -> tuple[list[str], list[str]]:
        database, session, obsidian = await _services(tmp_path)
        reopened: AsyncSession | None = None
        try:
            await save_note(
                obsidian.notes,
                build(
                    ObsidianSaveNote,
                    title="Persistent Target",
                    body="# Persistent Target\n",
                    alexandria_type=AlexandriaNoteType.CONTEXT,
                    note_id="ctx_persistent_target",
                    relative_path="Alexandria/Persistent Target.md",
                    frontmatter={"scope": "GLOBAL"},
                ),
            )
            await save_note(
                obsidian.notes,
                build(
                    ObsidianSaveNote,
                    title="Persistent Source",
                    body="# Persistent Source\n\nSee [[Persistent Target]].",
                    alexandria_type=AlexandriaNoteType.CONTEXT,
                    note_id="ctx_persistent_source",
                    relative_path="Alexandria/Persistent Source.md",
                    frontmatter={"scope": "GLOBAL"},
                ),
            )
            await session.commit()
            await session.close()

            reopened = database.session()
            persisted_rows = await reopened.scalars(
                select(ObsidianEdgeORM.edge_id).where(
                    ObsidianEdgeORM.source_note_id == "ctx_persistent_source"
                )
            )
            persisted = list(persisted_rows.all())
            repository = create_obsidian_index_repositories(session=reopened)
            reopened_obsidian = create_test_obsidian_runtime(
                repository=repository,
                vault_path=str(tmp_path / "vault"),
            )
            await save_note(
                reopened_obsidian.notes,
                build(
                    ObsidianSaveNote,
                    title="Persistent Source",
                    body="# Persistent Source\n\nRelationship removed.",
                    alexandria_type=AlexandriaNoteType.CONTEXT,
                    note_id="ctx_persistent_source",
                    relative_path="Alexandria/Persistent Source.md",
                    frontmatter={"scope": "GLOBAL"},
                ),
            )
            await reopened.commit()
            remaining_rows = await reopened.scalars(
                select(ObsidianEdgeORM.edge_id).where(
                    ObsidianEdgeORM.source_note_id == "ctx_persistent_source"
                )
            )
            remaining = list(remaining_rows.all())
        finally:
            await session.close()
            if reopened is not None:
                await reopened.close()
            await database.shutdown()
        return persisted, remaining

    persisted, remaining = anyio.run(scenario)

    assert len(persisted) == 1
    assert remaining == []
