"""Parity and boundary contracts for source index and identity snapshots."""

from __future__ import annotations

import asyncio
import os
from dataclasses import replace
from pathlib import Path
from threading import Event
from unittest.mock import patch

import anyio
import pytest

from app.obsidian.application.notes.lifecycle.obsidian_authoritative_read import (
    authoritative_note_from_index,
    authoritative_note_from_path,
)
from app.obsidian.application.notes.obsidian_note_indexer import (
    note_index_from_path,
    note_snapshot_payload_from_path,
)
from app.obsidian.application.service.vault import obsidian_vault_inventory_service
from app.obsidian.domain.event_enum.obsidian_enums import AlexandriaNoteType
from app.obsidian.infrastructure.obsidian_vault_config_store import (
    ObsidianVaultConfigStore,
)


def _write_source(
    tmp_path: Path,
    relative_path: str,
    frontmatter: str,
    body: str,
) -> Path:
    path = tmp_path / relative_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"---\n{frontmatter}---\n\n{body}\n", encoding="utf-8")
    return path


@pytest.mark.parametrize(
    ("relative_path", "frontmatter", "body", "note_type", "title"),
    [
        (
            "Alexandria/Contexts/コンテキスト.md",
            "id: ctx-unicode\n"
            "alexandria_type: context\n"
            "title: コンテキスト\n"
            "scope: GLOBAL\n"
            "status: current\n",
            "# コンテキスト\n\n本文",
            AlexandriaNoteType.CONTEXT,
            "コンテキスト",
        ),
        (
            "Alexandria/Notes/ユニコード.md",
            "id: job-unicode\n"
            "alexandria_type: job_plan\n"
            "status: reviewed\n"
            "project: プロジェクト\n"
            "tags:\n"
            "  - alpha\n"
            "  - ベータ\n"
            "related: Targets/Target.md\n",
            "See [[Target]].",
            AlexandriaNoteType.JOB_PLAN,
            "ユニコード",
        ),
    ],
)
def test_real_native_snapshot_matches_full_source_mapping(
    tmp_path: Path,
    relative_path: str,
    frontmatter: str,
    body: str,
    note_type: AlexandriaNoteType,
    title: str,
) -> None:
    """Full indexing and snapshots share every normalized source field."""
    path = _write_source(tmp_path, relative_path, frontmatter, body)

    full = note_index_from_path(path, relative_path, alexandria_root="Alexandria")
    snapshot = note_snapshot_payload_from_path(
        path, relative_path, max_source_bytes=None
    )

    assert full is not None
    assert snapshot is not None
    assert full.alexandria_type is note_type
    assert full.title == title
    assert replace(full, chunks=(), edges=()) == snapshot
    assert full.chunks
    assert snapshot.chunks == ()
    assert snapshot.edges == ()
    assert authoritative_note_from_path(
        tmp_path,
        relative_path,
        "Alexandria",
        indexed=None,
        expected_note_id=None,
        index_error=None,
    ) == authoritative_note_from_index(
        full, indexed=None, expected_note_id=None, index_error=None
    )
    if note_type is AlexandriaNoteType.JOB_PLAN:
        assert full.edges


@pytest.mark.parametrize(
    "frontmatter",
    [
        "alexandria_type: job_plan\ntitle: Missing Id\n",
        "id: invalid-type\nalexandria_type: invalid\n",
    ],
    ids=["missing-id", "invalid-type"],
)
def test_real_native_full_and_snapshot_reject_invalid_managed_frontmatter(
    tmp_path: Path,
    frontmatter: str,
) -> None:
    """Both source modes preserve the same managed id/type failures."""
    path = _write_source(tmp_path, "Alexandria/Notes/Invalid.md", frontmatter, "body")
    relative_path = "Alexandria/Notes/Invalid.md"

    for build in (
        lambda: note_index_from_path(path, relative_path, alexandria_root="Alexandria"),
        lambda: note_snapshot_payload_from_path(
            path, relative_path, max_source_bytes=None
        ),
    ):
        with pytest.raises(ValueError, match="FRONTMATTER_PARSE_ERROR"):
            build()


def test_real_native_full_and_snapshot_reject_secret_frontmatter(
    tmp_path: Path,
) -> None:
    """Secret-like source metadata is rejected before either native mode."""
    relative_path = "Alexandria/Notes/Secret.md"
    path = _write_source(
        tmp_path,
        relative_path,
        "id: secret-note\nalexandria_type: job_plan\ntoken: secret-value\n",
        "body",
    )

    for build in (
        lambda: note_index_from_path(path, relative_path, alexandria_root="Alexandria"),
        lambda: note_snapshot_payload_from_path(
            path, relative_path, max_source_bytes=None
        ),
    ):
        with pytest.raises(ValueError, match="FRONTMATTER_SECRET_DETECTED"):
            build()


def test_snapshot_enforces_source_byte_limit(
    tmp_path: Path,
) -> None:
    """Bounded source reads fail consistently before native parsing."""
    relative_path = "Alexandria/Notes/Oversized.md"
    source = "---\nid: oversized\nalexandria_type: job_plan\n---\n\nbody\n"
    path = tmp_path / relative_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source, encoding="utf-8")
    with pytest.raises(ValueError, match="SOURCE_SCAN_LIMIT_EXCEEDED"):
        note_snapshot_payload_from_path(
            path, relative_path, max_source_bytes=len(source.encode("utf-8")) - 1
        )


def test_source_snapshot_cache_never_outlives_a_rewrite_or_leaks_caller_mutation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Unchanged notes replay without parsing; a same-size rewrite is re-parsed."""
    frontmatter = "id: job-cache\nalexandria_type: job_plan\nstatus: reviewed\n"
    path = _write_source(tmp_path, "Alexandria/Notes/Cache.md", frontmatter, "first")
    os.utime(path, (1_000_000_000, 1_000_000_000))
    parses: list[Path] = []
    parse = obsidian_vault_inventory_service.note_snapshot_payload_from_path

    def counting_parse(path: Path, relative_path: str, max_source_bytes: int):
        parses.append(path)
        return parse(
            path=path, relative_path=relative_path, max_source_bytes=max_source_bytes
        )

    monkeypatch.setattr(
        obsidian_vault_inventory_service,
        "note_snapshot_payload_from_path",
        counting_parse,
    )

    async def scenario() -> None:
        store = ObsidianVaultConfigStore(str(tmp_path), "Alexandria", None)
        snapshot = obsidian_vault_inventory_service.ObsidianVaultInventoryService(
            store
        ).source_snapshot
        missing = await snapshot(10, "not-here")
        assert missing.complete and not missing.notes and missing.scanned_paths == 1
        first = await snapshot(10, "job-cache")
        first.notes[0].frontmatter["id"] = "mutated-by-caller"
        replayed = await snapshot(10)
        assert not (await snapshot(10, "not-here", max_total_bytes=1)).complete
        path.write_text(f"---\n{frontmatter}---\n\nother\n", encoding="utf-8")
        rewritten = await snapshot(10)
        fresh_again = await snapshot(10)

        assert replayed.notes[0].frontmatter["id"] == "job-cache"
        assert "first" in replayed.notes[0].body
        assert "other" in rewritten.notes[0].body
        # One ID scan and a fresh payload for the requested ID. The full replay is cached.
        assert len(parses) == 4
        assert fresh_again.complete is True

    anyio.run(scenario)


def test_overlapping_id_scans_reuse_parsing_but_rediscover_new_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A cancelled cold reader owns its scan until the next reader can recheck disk."""
    store = ObsidianVaultConfigStore(str(tmp_path), "Alexandria", None)
    first = obsidian_vault_inventory_service.ObsidianVaultInventoryService(store)
    other = obsidian_vault_inventory_service.ObsidianVaultInventoryService(store)
    fmt = "id: {}\nalexandria_type: job_plan\n"
    old = _write_source(tmp_path, "Alexandria/A.md", fmt.format("old"), "body")
    os.utime(old, (1_000_000_000, 1_000_000_000))
    started, release = Event(), Event()
    parses: list[Path] = []

    def blocked_parse(path: Path, relative_path: str, max_source_bytes: int):
        parses.append(path)
        if path == old:
            started.set()
            assert release.wait(timeout=5)
        return note_snapshot_payload_from_path(path, relative_path, max_source_bytes)

    monkeypatch.setattr(
        obsidian_vault_inventory_service,
        "note_snapshot_payload_from_path",
        blocked_parse,
    )

    async def scenario() -> None:
        async with asyncio.TaskGroup() as group:
            cold = group.create_task(first.source_snapshot(10, "new"))
            try:
                assert await asyncio.to_thread(started.wait, 5)
                new = _write_source(
                    tmp_path, "Alexandria/B.md", fmt.format("new"), "new"
                )
                os.utime(new, (1_000_000_000, 1_000_000_000))
                cold.cancel()
                missing = group.create_task(first.source_snapshot(10, "absent-a"))
                also_missing = group.create_task(other.source_snapshot(10, "absent-b"))
                queued = group.create_task(other.source_snapshot(10, "new"))
                await anyio.wait_all_tasks_blocked()
            finally:
                release.set()
        assert cold.cancelled()
        for check in (missing.result(), also_missing.result()):
            assert check.complete and check.scanned_paths == 2 and not check.notes
        assert [note.note_id for note in queued.result().notes] == ["new"]
        assert parses == [old, new, new]

    with patch.object(
        obsidian_vault_inventory_service,
        "scan_managed_markdown_paths",
        wraps=obsidian_vault_inventory_service.scan_managed_markdown_paths,
    ) as scans:
        anyio.run(scenario)
    # The cold scan, one complete scan for both waiters, then the matching body.
    assert scans.call_count == 3
