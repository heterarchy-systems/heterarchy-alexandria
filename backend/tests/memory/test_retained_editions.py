"""End-to-end time travel requires surviving sources and independently witnessed revisions."""

from __future__ import annotations

import os
from contextlib import aclosing
from datetime import UTC, datetime
from pathlib import Path

import anyio
import pytest
from tests.mcp.test_mcp_public_domain_roundtrip import (
    _client,
    _database_session,
    _payload,
    _run_tool,
    _server,
    _upsert_request,
    _with_lifespan,
)
from tests.memory.obsidian_context_seed import seed_obsidian_context

from app.cli.gateways.notes_http_gateway import NotesCrudHttpGateway
from app.obsidian.application.notes.obsidian_note_indexer import note_index_from_path
from app.obsidian.domain.entities.obsidian_note import ObsidianIndexError
from app.obsidian.domain.event_enum.obsidian_enums import ObsidianIndexErrorCode
from app.obsidian.infrastructure.repositories.obsidian_index_repository import (
    create_obsidian_index_repositories,
)


def test_verified_supersession_checks_the_prior_source_and_retains_the_dated_edition() -> (
    None
):
    async def scenario() -> None:
        server = _server()

        async def write(key, edition, body, **fields):
            args = _upsert_request(key=key, body=body)
            args["request"]["identity"].update(project="Edition Study", edition=edition)
            args["request"].update(
                available_at="2026-09-30T09:00:00Z",
                valid_from="2026-09-30T00:00:00Z",
                **fields,
            )
            return _payload(await _run_tool(server, "alexandria_verified_upsert", args))

        first = await write("orchid-a", "original", "Reported amount 100")
        raw = _payload(
            await _run_tool(
                server,
                "alexandria_read_note",
                {"note_id": first["note_id"], "raw": True},
            )
        )
        cutoff = datetime.now(UTC).isoformat()

        def correction(digest):
            return write(
                "orchid-b",
                "corrected",
                "Reported amount 90",
                supersedes_context_id=first["note_id"],
                provenance={
                    "evidence_refs": [f"obsidian:{first['note_id']}#sha256:{digest}"]
                },
            )

        with pytest.raises(Exception, match="409"):
            await correction("0" * 64)
        second = await correction(raw["content_hash"])
        assert (await correction(raw["content_hash"]))["note_id"] == second["note_id"]

        async def recall(note_id, known):
            request = {
                "project": "Edition Study",
                "include_scopes": ["PROJECT"],
                "scope_mode": "STRICT",
                "query": "Reported amount",
                "exact_only": True,
                "exact_selector": {"note_id": note_id},
                "known_at": known,
                "as_of": "2026-09-30T15:00:00Z",
            }
            return _payload(
                await _run_tool(server, "alexandria_recall", {"request": request})
            )

        now = datetime.now(UTC).isoformat()
        before = await recall(first["note_id"], cutoff)
        assert "Reported amount 100" in str(before["matches"]) and second[
            "note_id"
        ] not in str(before)
        assert not (await recall(second["note_id"], cutoff))["matches"]
        assert not (await recall(first["note_id"], now))["matches"]
        assert "Reported amount 90" in str(
            (await recall(second["note_id"], now))["matches"]
        )

    anyio.run(_with_lifespan, scenario)


def test_dated_correction_preserves_old_evidence_without_exposing_later_text() -> None:
    async def scenario() -> None:
        server = _server()
        creation = _upsert_request(
            key="history-observation",
            body="Orchid opening value 100 Orchid comparison Orchid",
        )
        creation["request"]["identity"].update(project="history-only", entity="orchid")
        creation["request"]["available_at"] = "2026-09-30T00:00:00Z"
        receipt = _payload(
            await _run_tool(server, "alexandria_verified_upsert", creation)
        )
        note_id = receipt["note_id"]
        selector = {"exact_only": True, "exact_selector": {"note_id": note_id}}
        vault = Path(os.environ["SERVICE_OBSIDIAN_VAULT_PATH"])
        async with _database_session() as session:
            for i in range(2):
                await seed_obsidian_context(
                    session,
                    vault,
                    note_id=f"mention-{i}",
                    title="Incidental mention",
                    relative_path=f"Alexandria/editions/mention-{i}.md",
                    body=f"Reference to Orchid {i}",
                    project="history-only",
                    extra_frontmatter={
                        "available_at": "2026-09-30T00:00:00Z",
                        "valid_from": f"2026-10-0{i + 1}T00:00:00Z",
                    },
                )
        before = datetime.now(UTC).isoformat()
        async with _database_session() as session:
            for i in range(7):
                await seed_obsidian_context(
                    session,
                    vault,
                    note_id=f"later-{i}",
                    title=f"Later release {i}",
                    body="Incidental " * 8 + str(i),
                    project="history-only",
                    extra_frontmatter={"available_at": "2026-09-30T00:00:00Z"},
                )
        request = {
            "query": "Orchid",
            "project": "history-only",
            "scope_mode": "STRICT",
            "include_scopes": ["PROJECT"],
            "as_of": before,
            "known_at": before,
        }

        async def recall(**overrides):
            return _payload(
                await _run_tool(
                    server, "alexandria_recall", {"request": request | overrides}
                )
            )

        assert not (await recall(**selector, known_at="2026-10-01T00:00:00Z"))[
            "matches"
        ]
        title = {"query": "Incidental mention", "strategy": "TITLE_ONLY", "limit": 1}
        unique = await recall(**title, as_of="2026-10-01T12:00:00Z")
        assert unique["outcome"] == "MATCHED" and "AMBIGUOUS_TITLE" not in str(unique)
        assert "Reference to Orchid 0" in str(unique["matches"])
        ambiguous = await recall(**title)
        assert ambiguous["outcome"] == "NO_CONFIDENT_MATCH"
        assert "AMBIGUOUS_TITLE" in str(ambiguous)
        then = await recall(query="Incidental", strategy="FTS_ONLY", limit=1)
        assert then["matches"] and "Incidental mention" in str(then["matches"])
        raw = _payload(
            await _run_tool(
                server, "alexandria_read_note", {"note_id": note_id, "raw": True}
            )
        )
        async with aclosing(_client()) as client:
            await NotesCrudHttpGateway(client).patch_note_body(
                path=receipt["canonical_path"],
                expected_content_hash=raw["content_hash"],
                old_text="Orchid opening value 100 Orchid comparison Orchid",
                new_text="Jasmine corrected value 90",
                replacements=None,
            )
        after = datetime.now(UTC).isoformat()
        old = await recall(**selector)
        assert old["outcome"] == "MATCHED" and old["trace"]["search_call_count"] == 0
        assert (
            "Orchid opening value 100 Orchid comparison Orchid"
            in old["matches"][0]["match"]["context"]["content"]
        )
        assert "Jasmine" not in str(old)
        assert old["matches"][0]["provenance"]["source_revision"] == raw["content_hash"]
        latest = await recall(**selector, known_at=after)
        assert (
            "Jasmine corrected value 90"
            in latest["matches"][0]["match"]["context"]["content"]
        )
        assert not (await recall(query="Jasmine", strategy="FTS_ONLY"))["matches"]
        prior_search = await recall(strategy="FTS_ONLY", limit=1)
        assert "Orchid opening value 100 Orchid comparison Orchid" in str(
            prior_search["matches"]
        )
        assert not (await recall(**selector, project="another"))["matches"]
        assert not (await recall(**selector, entity="wrong"))["matches"]
        assert not (await recall(strategy="FTS_ONLY", entity="wrong"))["matches"]
        path = vault / receipt["canonical_path"]
        async with _database_session() as session:
            repo = create_obsidian_index_repositories(session=session)
            await repo.errors.record_index_error(
                ObsidianIndexError(
                    note_path=receipt["canonical_path"],
                    context_id=note_id,
                    error_code=ObsidianIndexErrorCode.INDEX_WRITE_FAILED,
                    error_message="temporary index outage",
                    detected_at=datetime.now(UTC),
                )
            )
            await session.commit()
            assert not (await recall(**selector))["matches"]
            payload = note_index_from_path(
                path, receipt["canonical_path"], "Alexandria"
            )
            assert payload is not None
            await repo.writes.upsert_note(payload)
            await session.commit()
        assert "Orchid opening value 100 Orchid comparison Orchid" in str(
            (await recall(**selector))["matches"]
        )
        assert "Jasmine corrected value 90" in str(
            (await recall(**selector, known_at=after))["matches"]
        )
        path.unlink()
        assert not (await recall(**selector))["matches"]
        assert "Orchid opening value 100 Orchid comparison Orchid" not in str(
            (await recall(strategy="FTS_ONLY"))["matches"]
        )

    anyio.run(_with_lifespan, scenario)
