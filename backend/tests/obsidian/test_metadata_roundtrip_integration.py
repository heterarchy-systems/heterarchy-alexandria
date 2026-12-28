"""Canonical metadata save, index, search, and reindex integration tests."""

from __future__ import annotations

import os
from datetime import timedelta
from pathlib import Path

import anyio
from tests.contract_builder import build
from tests.obsidian.note_seed import save_note
from tests.obsidian.runtime_fixture import create_test_obsidian_runtime

from app.obsidian.domain.contracts.obsidian_contracts import (
    ObsidianSaveNote,
    ObsidianSearchQuery,
)
from app.obsidian.domain.event_enum.obsidian_enums import AlexandriaNoteType
from app.obsidian.infrastructure.models.obsidian_index_models import ObsidianFileORM
from app.obsidian.infrastructure.repositories.obsidian_index_repository import (
    create_obsidian_index_repositories,
)
from app.obsidian.interface.schemas.obsidian.notes.obsidian_note_schema import (
    ObsidianNoteResponse,
)
from app.shared.infrastructure.database import Database
from app.shared.types.extra_types import JSONObject


def test_dogfood_metadata_round_trips_through_markdown_index_and_search(
    tmp_path: Path,
) -> None:
    """Typed metadata should survive canonical save, search, and full reindex."""

    async def scenario() -> tuple[str, JSONObject, JSONObject]:
        database = Database(
            database_url=os.environ["DATABASE_URL"],
        )
        session = database.session()
        service = create_test_obsidian_runtime(
            repository=create_obsidian_index_repositories(session=session),
            vault_path=str(tmp_path / "vault"),
        )
        try:
            saved = await save_note(
                service.notes,
                build(
                    ObsidianSaveNote,
                    title="Dogfood Metadata Round Trip",
                    body=(
                        "# Dogfood Metadata Round Trip\n\n"
                        "https://example.com/news/2026/07/29/article-123\n"
                        "https://example.com/article?id=12345\n"
                        "https://example.com/article?id=12345"
                        "&access_token=SECRET\n"
                    ),
                    alexandria_type=AlexandriaNoteType.CONTEXT,
                    note_id="dogfood_metadata_round_trip",
                    project="Evidence Intelligence",
                    tags=(
                        "Evidence Intelligence",
                        "Closing Review v3",
                        "Market",
                        "KRX",
                        "2026-07-29",
                    ),
                    frontmatter={
                        "scope": "PROJECT",
                        "report": "Closing Review v3",
                        "date": "2026-07-29",
                        "source_of_truth": True,
                        "evidence_refs": ("E-MKT-001", "E-MKT-002"),
                        "artifact_refs": (),
                    },
                ),
            )
            raw_path = tmp_path / "vault" / saved.relative_path
            raw_markdown = raw_path.read_text(encoding="utf-8")
            indexed = await session.get(ObsidianFileORM, saved.note_id)
            assert indexed is not None
            indexed_metadata = dict(indexed.frontmatter_json)

            tag_hits = await service.notes.search(
                ObsidianSearchQuery(
                    query="Dogfood Metadata Round Trip",
                    project="Evidence Intelligence",
                    tags=("Evidence Intelligence", "2026-07-29"),
                    alexandria_type=None,
                ),
                refresh=False,
            )
            project_hits = await service.notes.search(
                ObsidianSearchQuery(
                    query="Dogfood Metadata Round Trip",
                    project="Evidence Intelligence",
                    alexandria_type=None,
                ),
                refresh=False,
            )
            newer = await save_note(
                service.notes,
                build(
                    ObsidianSaveNote,
                    title="Recent Untagged Note",
                    body="# Recent Untagged Note\n",
                    alexandria_type=AlexandriaNoteType.CONTEXT,
                    note_id="dogfood_metadata_recent_untagged",
                    project="Evidence Intelligence",
                    tags=("Evidence Intelligence",),
                    frontmatter={"scope": "PROJECT"},
                ),
            )
            untagged = await session.get(ObsidianFileORM, newer.note_id)
            assert untagged is not None
            untagged.modified_at = indexed.modified_at + timedelta(seconds=1)
            await session.flush()
            recent_tag_hits = await service.notes.search(
                ObsidianSearchQuery(
                    query="",
                    limit=1,
                    project="Evidence Intelligence",
                    tags=("Evidence Intelligence", "2026-07-29"),
                    alexandria_type=AlexandriaNoteType.CONTEXT,
                ),
                refresh=False,
            )

            for results in (tag_hits, project_hits, recent_tag_hits):
                assert [note.note_id for note in results] == [saved.note_id]

            await service.vault.reindex()
            read_back = await service.notes.reader.read_note(saved.note_id)
            response_metadata = ObsidianNoteResponse.from_entity(
                read_back
            ).model_dump()["frontmatter"]
            return raw_markdown, indexed_metadata, response_metadata
        finally:
            await session.close()
            await database.shutdown()

    raw, indexed, response = anyio.run(scenario)
    assert "tags:\n  - Evidence Intelligence" in raw
    assert "\ntags: '(" not in raw
    assert "\nsource_of_truth: true\n" in raw
    assert "evidence_refs:\n  - E-MKT-001\n  - E-MKT-002" in raw
    assert "artifact_refs: []" in raw
    assert "https://example.com/news/2026/07/29/article-123" in raw
    assert "https://example.com/article?id=12345\n" in raw
    assert "https://example.com/article?id=12345&access_token=<REDACTED>" in raw

    for metadata in (indexed, response):
        assert metadata["source_of_truth"] is True
        assert metadata["evidence_refs"] == ["E-MKT-001", "E-MKT-002"]
        assert metadata["artifact_refs"] == []
        assert metadata["tags"] == [
            "Evidence Intelligence",
            "Closing Review v3",
            "Market",
            "KRX",
            "2026-07-29",
        ]
