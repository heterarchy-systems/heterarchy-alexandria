"""MemoryCompactNoteStore stat-cache and non-blocking query delegate contracts."""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import anyio
import pytest
from tests.in_process_index_lock import create_test_index_maintenance_coordinator

import app.memory.infrastructure.repositories.memory_compacts.note_store as note_store_module
from app.memory.domain.entities.memory_compact import (
    MemoryCompact,
    MemoryCompactSourceRef,
)
from app.memory.domain.event_enum.memory_compact_enums import MemoryCompactStatus
from app.memory.infrastructure.repositories.memory_compact_repository import (
    ObsidianMemoryCompactRepository,
)
from app.memory.infrastructure.repositories.memory_compacts.note_store import (
    MemoryCompactNoteStore,
)
from app.memory.infrastructure.repositories.memory_compacts.obsidian_markdown_parser import (
    read_compact_file,
)
from app.memory.infrastructure.repositories.memory_compacts.obsidian_markdown_serializer import (
    serialize_compact,
)
from app.obsidian.infrastructure.markdown import atomic_markdown_write

_NOTES_DIR = "Alexandria/Memory Compacts"
_BASE_TIME = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)


def _make_compact(
    compact_id: str,
    *,
    project: str | None = "alexandria",
    status: MemoryCompactStatus = MemoryCompactStatus.DRAFT,
    body: str = "Initial compact body.",
    offset_hours: int = 0,
) -> MemoryCompact:
    timestamp = _BASE_TIME + timedelta(hours=offset_hours)
    return MemoryCompact(
        id=compact_id,
        project=project,
        covered_from=timestamp - timedelta(days=1),
        covered_to=timestamp,
        markdown_body=body,
        status=status,
        source_refs=(
            MemoryCompactSourceRef(
                id=f"ref-{compact_id}",
                compact_id=compact_id,
                source_type="CONTEXT",
                source_id=f"ctx-{compact_id}",
                title="Source note",
                detail_path=f"Alexandria/Contexts/{compact_id}.md",
                source_hash=None,
            ),
        ),
        created_at=_BASE_TIME,
        updated_at=timestamp,
        archived_at=None,
        review_verdict=None,
        review_score=None,
        review_max_score=None,
        reviewed_at=None,
        reviewed_body_hash=None,
        review_receipt_hash=None,
        source_set_hash=None,
        compaction_policy_version=None,
        generation_revision=None,
        generated_at=None,
    )


def _write_raw_note(store: MemoryCompactNoteStore, compact: MemoryCompact) -> Path:
    path = store._compact_path(compact.id, created_at=compact.created_at)
    assert path is not None
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(serialize_compact(compact), encoding="utf-8")
    return path


def test_note_store_caches_parsed_compacts_by_mtime_ns_and_size(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Warm reads and ID lookups avoid re-parsing unchanged files while tracking edits and deletes."""
    vault_path = tmp_path / "vault"
    store = MemoryCompactNoteStore(vault_path=vault_path, relative_dir=_NOTES_DIR)
    first_path = _write_raw_note(store, _make_compact("compact-1", offset_hours=1))
    second_path = _write_raw_note(
        store,
        _make_compact(
            "compact-2",
            status=MemoryCompactStatus.CURRENT,
            offset_hours=2,
        ),
    )

    parsed_paths: list[Path] = []

    def counting_read_compact_file(path: Path) -> MemoryCompact | None:
        parsed_paths.append(path)
        return read_compact_file(path)

    monkeypatch.setattr(
        note_store_module,
        "read_compact_file",
        counting_read_compact_file,
    )

    # Cold scan parses each file once.
    initial = store.read_all()
    assert {item.id for item in initial} == {"compact-1", "compact-2"}
    assert len(parsed_paths) == 2

    # A warm lookup reads the cached object without reparsing.
    parsed_paths.clear()
    assert len(store.read_all()) == 2
    fetched = store.get("compact-2")
    assert fetched is not None and fetched.id == "compact-2"
    assert store.get("missing-compact") is None
    assert parsed_paths == []

    # Sync clients may preserve both length and mtime during atomic replacement.
    info = first_path.stat()
    replacement = first_path.with_suffix(".new")
    replacement.write_bytes(first_path.read_bytes().replace(b"Initial", b"Revised"))
    os.utime(replacement, ns=(info.st_atime_ns, info.st_mtime_ns))
    replacement.replace(first_path)
    changed = store.get("compact-1")
    assert changed is not None and changed.markdown_body == "Revised compact body."
    parsed_paths.clear()

    # In-process store.write refreshes the cache entry for the written file only.
    updated_first = _make_compact(
        "compact-1",
        body="Updated via store.write.",
        offset_hours=3,
    )
    store.write(updated_first)
    assert parsed_paths == [first_path]
    parsed_paths.clear()
    re_fetched_first = store.get("compact-1")
    assert re_fetched_first is not None
    assert re_fetched_first.markdown_body == "Updated via store.write."
    assert parsed_paths == []

    # Out-of-band external edit changing mtime_ns/size invalidates only that file.
    externally_edited = _make_compact(
        "compact-2",
        status=MemoryCompactStatus.CURRENT,
        body="Edited externally on disk with new length.",
        offset_hours=4,
    )
    second_path.write_text(serialize_compact(externally_edited), encoding="utf-8")
    stat_now = second_path.stat()
    os.utime(
        second_path,
        ns=(stat_now.st_atime_ns, stat_now.st_mtime_ns + 1_000_000),
    )
    refreshed_second = store.get("compact-2")
    assert refreshed_second is not None
    assert (
        refreshed_second.markdown_body == "Edited externally on disk with new length."
    )
    assert parsed_paths == [second_path]

    # store.delete and external unlink evict deleted paths cleanly.
    parsed_paths.clear()
    store.delete("compact-1")
    assert store.get("compact-1") is None
    assert not first_path.exists()

    second_path.unlink()
    assert store.read_all() == []
    assert parsed_paths == []


def test_note_store_keeps_the_old_note_when_the_new_one_cannot_be_synced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A note must never be replaced by content that may not be on disk."""
    store = MemoryCompactNoteStore(
        vault_path=tmp_path / "vault", relative_dir=_NOTES_DIR
    )
    store.write(_make_compact("compact-1"))
    (path,) = (tmp_path / "vault").rglob("compact-1.md")

    def fail_sync(descriptor: int) -> None:
        raise OSError("synthetic fsync failure")

    with monkeypatch.context() as patcher:
        patcher.setattr(atomic_markdown_write.os, "fsync", fail_sync)
        with pytest.raises(OSError, match="synthetic fsync failure"):
            store.write(_make_compact("compact-1", body="Changed.", offset_hours=1))

    retained = store.get("compact-1")
    assert retained is not None and retained.markdown_body == "Initial compact body."
    assert list(path.parent.iterdir()) == [path]


def test_query_delegate_reads_off_loop_without_blocking_on_exclusive_creation_lock(
    tmp_path: Path,
) -> None:
    """Pure repository reads (get, list_compacts, current) do not acquire creation_lock."""

    async def scenario() -> None:
        vault_path = tmp_path / "vault"
        repository = ObsidianMemoryCompactRepository(
            vault_path=vault_path,
            relative_dir=_NOTES_DIR,
            index_maintenance_coordinator=create_test_index_maintenance_coordinator(),
        )
        _write_raw_note(
            repository._store,
            _make_compact(
                "current-1",
                project="alexandria",
                status=MemoryCompactStatus.CURRENT,
                offset_hours=2,
            ),
        )
        _write_raw_note(
            repository._store,
            _make_compact(
                "draft-1",
                project="alexandria",
                status=MemoryCompactStatus.DRAFT,
                offset_hours=1,
            ),
        )

        # Hold the exclusive cross-process creation lock on another repository instance
        # targeting the same vault directory to prove pure reads never contend on it.
        competing_writer = ObsidianMemoryCompactRepository(
            vault_path=vault_path,
            relative_dir=_NOTES_DIR,
            index_maintenance_coordinator=create_test_index_maintenance_coordinator(),
        )
        async with competing_writer.creation_guard():
            with anyio.fail_after(2.0):
                current = await repository.current(project="alexandria")
                fetched = await repository.get("draft-1")
                listed, total = await repository.list_compacts(
                    project="alexandria",
                    status=None,
                    covered_after=None,
                    covered_before=None,
                )

        assert current is not None and current.id == "current-1"
        assert fetched is not None and fetched.id == "draft-1"
        assert total == 2
        assert [item.id for item in listed] == ["current-1", "draft-1"]

    anyio.run(scenario)
