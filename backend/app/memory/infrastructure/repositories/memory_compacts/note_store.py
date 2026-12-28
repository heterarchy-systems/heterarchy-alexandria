"""Low-level Obsidian note storage for Memory Compact artifacts."""

from __future__ import annotations

import threading
from datetime import datetime
from pathlib import Path

from app.memory.domain.entities.memory_compact import MemoryCompact
from app.memory.infrastructure.repositories.memory_compacts.obsidian_markdown_contracts import (
    NOTE_SUFFIX,
)
from app.memory.infrastructure.repositories.memory_compacts.obsidian_markdown_parser import (
    read_compact_file,
)
from app.memory.infrastructure.repositories.memory_compacts.obsidian_markdown_path_policy import (
    is_safe_note_id,
    resolve_base_dir,
)
from app.memory.infrastructure.repositories.memory_compacts.obsidian_markdown_serializer import (
    serialize_compact,
)
from app.obsidian.infrastructure.markdown.atomic_markdown_write import (
    atomic_write_markdown,
)

type FileStamp = tuple[int, int, int, int, int]
type CachedCompactEntry = tuple[FileStamp, MemoryCompact | None]


class MemoryCompactNoteStore:
    """Scan, read, atomically write, and delete Memory Compact Markdown notes."""

    def __init__(self, vault_path: str | Path, relative_dir: str | Path) -> None:
        self._base_dir = resolve_base_dir(vault_path, relative_dir)
        self._lock = threading.RLock()
        self._cache: dict[Path, CachedCompactEntry] = {}
        self._by_id: dict[str, MemoryCompact] = {}
        self._paths_by_id: dict[str, tuple[Path, ...]] = {}

    def read_all(self) -> list[MemoryCompact]:
        """Read the newest representation of every compact id."""
        with self._lock:
            self._refresh_indexes()
            return list(self._by_id.values())

    def get(self, compact_id: str) -> MemoryCompact | None:
        """Read one compact by stable id using the stat-validated index.

        Returns:
            Matching compact when present.
        """
        with self._lock:
            self._refresh_indexes()
            return self._by_id.get(compact_id)

    def write(self, compact: MemoryCompact) -> None:
        """Atomically write one Memory Compact note and refresh cached indexes.

        Raises:
            ValueError: When the compact identifier cannot be used as a safe note filename.
        """
        with self._lock:
            path = self._compact_path(compact.id, created_at=compact.created_at)
            if path is None:
                raise ValueError("Memory Compact id cannot be used as a note filename")
            self._refresh_indexes()
            atomic_write_markdown(path=path, content=serialize_compact(compact))
            _refresh_entry(path, self._cache)
            current = self._cache.get(path)
            if (
                current is not None
                and current[1] is not None
                and current[1].id == compact.id
            ):
                for old in self._paths_by_id.get(compact.id, ()):
                    if old != path:
                        if old.exists():
                            old.unlink()
                        self._cache.pop(old, None)
            self._by_id, self._paths_by_id = _rebuild_indexes(self._cache)

    def delete(self, compact_id: str) -> None:
        """Delete one Memory Compact note by stable id and evict cached entries."""
        if not is_safe_note_id(compact_id):
            return
        with self._lock:
            self._refresh_indexes()
            matching_paths = self._paths_by_id.get(compact_id, ())
            if not matching_paths:
                return
            for path in matching_paths:
                if path.exists():
                    path.unlink()
                self._cache.pop(path, None)
            self._by_id, self._paths_by_id = _rebuild_indexes(self._cache)

    def _refresh_indexes(self) -> None:
        unseen = set(self._cache)
        dirty = False
        for path in self._base_dir.rglob(f"*{NOTE_SUFFIX}"):
            unseen.discard(path)
            dirty |= _refresh_entry(path, self._cache)
        for path in unseen:
            del self._cache[path]
        if dirty or unseen:
            self._by_id, self._paths_by_id = _rebuild_indexes(self._cache)

    def _compact_path(
        self,
        compact_id: str,
        created_at: datetime,
    ) -> Path | None:
        """Resolve the canonical note path for a Memory Compact identifier and creation date.

        Returns:
            Resolved Markdown note path when the identifier is safe, otherwise None.
        """
        if not is_safe_note_id(compact_id):
            return None
        directory = (
            self._base_dir / f"{created_at.year:04d}" / f"{created_at.month:02d}"
        )
        return directory / f"{compact_id}{NOTE_SUFFIX}"


def _file_stamp(path: Path) -> FileStamp:
    stat = path.stat()
    return stat.st_dev, stat.st_ino, stat.st_ctime_ns, stat.st_mtime_ns, stat.st_size


def _refresh_entry(path: Path, cache: dict[Path, CachedCompactEntry]) -> bool:
    """Cache only a stable read. A second racing edit defers this path until the next scan."""
    try:
        stamp = _file_stamp(path)
        if (entry := cache.get(path)) is not None and entry[0] == stamp:
            return False
        for _ in range(2):
            compact = read_compact_file(path)
            after = _file_stamp(path)
            if stamp == after:
                cache[path] = (stamp, compact)
                return True
            stamp = after
    except OSError:
        return cache.pop(path, None) is not None
    return cache.pop(path, None) is not None


def _rebuild_indexes(
    cache: dict[Path, CachedCompactEntry],
) -> tuple[dict[str, MemoryCompact], dict[str, tuple[Path, ...]]]:
    """Rebuild deduplicated compact and file-path indexes from cached records.

    Returns:
        Tuple of ``(compacts_by_id, matching_paths_by_id)`` maps.
    """
    compacts_by_id: dict[str, MemoryCompact] = {}
    paths_accum: dict[str, list[Path]] = {}
    for path in sorted(cache):
        _, compact = cache[path]
        if is_safe_note_id(path.stem):
            paths_accum.setdefault(path.stem, []).append(path)
        if compact is None:
            continue
        if compact.id != path.stem and is_safe_note_id(compact.id):
            paths_accum.setdefault(compact.id, []).append(path)
        existing = compacts_by_id.get(compact.id)
        if existing is None or _compact_sort_key(compact) > _compact_sort_key(existing):
            compacts_by_id[compact.id] = compact
    paths_by_id = {key: tuple(items) for key, items in paths_accum.items()}
    return compacts_by_id, paths_by_id


def _compact_sort_key(compact: MemoryCompact) -> tuple[datetime, datetime]:
    """Build a chronological sort key ordering compacts by update and creation time.

    Returns:
        Tuple of ``(updated_at, created_at)`` timestamps.
    """
    return compact.updated_at, compact.created_at
