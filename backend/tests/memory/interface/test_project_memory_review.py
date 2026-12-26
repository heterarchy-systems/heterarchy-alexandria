"""Project review uses current source bytes and never mutates the index."""

from __future__ import annotations

import os
from pathlib import Path

import anyio
import pytest
from tests.mcp.test_mcp_public_domain_roundtrip import (
    _client,
    _database_session,
    _with_lifespan,
)
from tests.memory.obsidian_context_seed import seed_obsidian_context

from app.cli.gateways.ops_http_gateway import OpsStatusHttpGateway
from app.mcp_server.backend_api_client import AlexandriaApiError
from app.memory.domain.event_enum.context_enums import ContextScope
from app.obsidian.application.notes.obsidian_note_indexer import note_index_from_path
from app.obsidian.infrastructure.repositories.obsidian_index_repository import (
    create_obsidian_index_repositories,
)


def test_review_pages_keep_private_notes_out_and_preserve_different_editions() -> None:
    async def scenario() -> None:
        vault = Path(os.environ["SERVICE_OBSIDIAN_VAULT_PATH"])
        async with _database_session() as session:
            for key, fields in (
                ("a", {}),
                ("b", {"valid_to": "2000-01-01T00:00:00Z"}),
                ("c", {"memory_function": "PROCEDURAL"}),
                ("d", {"visibility": "USER", "user_id": "private-owner"}),
            ):
                await seed_obsidian_context(
                    session,
                    vault,
                    note_id=key,
                    title="Note " + key,
                    body="Body of " + key,
                    project="review",
                    scope=ContextScope.PROJECT,
                    relative_path=f"Alexandria/review/{key}.md",
                    extra_frontmatter=fields,
                )
            await seed_obsidian_context(
                session,
                vault,
                note_id="foreign",
                title="Other",
                body="Other",
                project="another",
            )
            # A legacy import can predate the write-time duplicate fence.
            repo = create_obsidian_index_repositories(session=session)
            path = vault / "Alexandria/review/a.md"
            for key in ("e", "f"):
                copy = path.with_name(key + ".md")
                raw = path.read_text()
                split = raw.splitlines(keepends=True)
                index = next(
                    i for i, line in enumerate(split) if line.startswith("id:")
                )
                split[index] = f"id: {key}\n"
                if key == "f":
                    split.insert(index + 1, "edition: annual\n")
                copy.write_text("".join(split))
                note = note_index_from_path(
                    copy, copy.relative_to(vault).as_posix(), "Alexandria"
                )
                assert note is not None
                await repo.writes.upsert_note(note)
            await session.commit()
        client = _client()
        gateway = OpsStatusHttpGateway(client)
        try:
            first = await gateway.memory_review("review", None, 2)
            assert first["next_after"] == "b"
            assert first["items"] == [
                {"note_id": "b", "reasons": ["expired"], "duplicate_of": None}
            ]
            second = await gateway.memory_review("review", first["next_after"], 2)
            assert second["next_after"] == "e" and second["examined"] == 2
            assert second["items"] == [
                {"note_id": "c", "reasons": ["procedure_review"], "duplicate_of": None},
                {"note_id": "e", "reasons": ["duplicate"], "duplicate_of": "a"},
            ]
            last = await gateway.memory_review("review", second["next_after"], 2)
            assert last == {"next_after": None, "examined": 1, "items": []}
            (vault / "Alexandria/review/c.md").unlink()
            with pytest.raises(AlexandriaApiError, match="source") as err:
                await gateway.memory_review("review", "b", 2)
            assert "review/c.md" not in str(err.value)
        finally:
            await client.aclose()

    anyio.run(_with_lifespan, scenario)
