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

type CachedCompactEntry = tuple[int, int, MemoryCompact | None]


class MemoryCompactNoteStore:
    """Scan, read, atomically write, and delete Memory Compact Markdown notes."""

    def __init__(self, vault_path: str | Path, relative_dir: str | Path) -> None:
        """Create the note store with an in-memory stat-validated parse cache.

        Args:
            vault_path: Obsidian vault root path.
            relative_dir: Relative folder for Memory Compact notes.
        """
        self._base_dir = resolve_base_dir(vault_path, relative_dir)
        self._lock = threading.RLock()
        self._cache: dict[Path, CachedCompactEntry] = {}
        self._by_id: dict[str, MemoryCompact] = {}
        self._paths_by_id: dict[str, tuple[Path, ...]] = {}

    def read_all(self) -> list[MemoryCompact]:
        """Read the newest representation of every compact id.

        Returns:
            Deduplicated Memory Compact entities.
        """
        with self._lock:
            self._by_id, self._paths_by_id = _sync_store_cache(
                self._base_dir,
                self._cache,
                self._by_id,
                self._paths_by_id,
            )
            return list(self._by_id.values())

    def get(self, compact_id: str) -> MemoryCompact | None:
        """Read one compact by stable id using the stat-validated index.

        Args:
            compact_id: Memory Compact identifier.

        Returns:
            Matching compact when present.
        """
        with self._lock:
            self._by_id, self._paths_by_id = _sync_store_cache(
                self._base_dir,
                self._cache,
                self._by_id,
                self._paths_by_id,
            )
            return self._by_id.get(compact_id)

    def write(self, compact: MemoryCompact) -> None:
        """Atomically write one Memory Compact note and refresh cached indexes.

        Args:
            compact: Memory Compact entity to persist.

        Raises:
            ValueError: When the compact identifier cannot be used as a safe note filename.
        """
        with self._lock:
            existing_paths = self._paths_for_compact_id(compact.id)
            path = self._compact_path(compact.id, created_at=compact.created_at)
            if path is None:
                raise ValueError("Memory Compact id cannot be used as a note filename")
            path.parent.mkdir(parents=True, exist_ok=True)
            temp_path = path.with_suffix(f"{NOTE_SUFFIX}.tmp")
            temp_path.write_text(serialize_compact(compact), encoding="utf-8")
            temp_path.replace(path)
            parsed = read_compact_file(path)
            try:
                file_stat = path.stat()
            except OSError:
                self._cache.pop(path, None)
            else:
                self._cache[path] = (file_stat.st_mtime_ns, file_stat.st_size, parsed)
            for existing_path in existing_paths:
                if existing_path != path:
                    if existing_path.exists():
                        existing_path.unlink()
                    self._cache.pop(existing_path, None)
            self._by_id, self._paths_by_id = _rebuild_indexes(self._cache)

    def delete(self, compact_id: str) -> None:
        """Delete one Memory Compact note by stable id and evict cached entries.

        Args:
            compact_id: Memory Compact identifier.
        """
        with self._lock:
            matching_paths = self._paths_for_compact_id(compact_id)
            if not matching_paths:
                return
            for path in matching_paths:
                if path.exists():
                    path.unlink()
                self._cache.pop(path, None)
            self._by_id, self._paths_by_id = _rebuild_indexes(self._cache)

    def _paths_for_compact_id(self, compact_id: str) -> list[Path]:
        """Find all note files matching a given Memory Compact identifier.

        Args:
            compact_id: Memory Compact identifier to locate.

        Returns:
            List of matching Markdown note paths.
        """
        if not is_safe_note_id(compact_id) or not self._base_dir.exists():
            return []
        with self._lock:
            self._by_id, self._paths_by_id = _sync_store_cache(
                self._base_dir,
                self._cache,
                self._by_id,
                self._paths_by_id,
            )
            return list(self._paths_by_id.get(compact_id, ()))

    def _compact_path(
        self,
        compact_id: str,
        created_at: datetime | None = None,
    ) -> Path | None:
        """Resolve the canonical note path for a Memory Compact identifier and creation date.

        Args:
            compact_id: Memory Compact identifier.
            created_at: Optional creation timestamp used to partition year/month folders.

        Returns:
            Resolved Markdown note path when the identifier is safe, otherwise None.
        """
        if not is_safe_note_id(compact_id):
            return None
        directory = self._base_dir
        if created_at is not None:
            directory = directory / f"{created_at.year:04d}" / f"{created_at.month:02d}"
        return directory / f"{compact_id}{NOTE_SUFFIX}"


def _sync_store_cache(
    base_dir: Path,
    cache: dict[Path, CachedCompactEntry],
    current_by_id: dict[str, MemoryCompact],
    current_paths_by_id: dict[str, tuple[Path, ...]],
) -> tuple[dict[str, MemoryCompact], dict[str, tuple[Path, ...]]]:
    """Synchronize path-keyed stat metadata and re-parse only changed Markdown files.

    Args:
        base_dir: Configured Memory Compact root directory.
        cache: Mutable path-to-stat-and-entity dictionary protected by caller lock.
        current_by_id: Previously built ``compact_id -> MemoryCompact`` index.
        current_paths_by_id: Previously built ``compact_id -> paths`` index.

    Returns:
        Updated ``(by_id, paths_by_id)`` indexes when changed, or existing indexes.
    """
    paths = _note_paths(base_dir)
    if not paths:
        if not cache:
            return current_by_id, current_paths_by_id
        cache.clear()
        return {}, {}

    seen: set[Path] = set()
    dirty = False
    for path in paths:
        try:
            before_stat = path.stat()
        except OSError:
            if cache.pop(path, None) is not None:
                dirty = True
            continue
        seen.add(path)
        mtime_ns = before_stat.st_mtime_ns
        size = before_stat.st_size
        cached = cache.get(path)
        if cached is not None and cached[0] == mtime_ns and cached[1] == size:
            continue
        compact = read_compact_file(path)
        try:
            after_stat = path.stat()
        except OSError:
            cache.pop(path, None)
            dirty = True
            continue
        if after_stat.st_mtime_ns == mtime_ns and after_stat.st_size == size:
            cache[path] = (mtime_ns, size, compact)
        else:
            retry_compact = read_compact_file(path)
            cache[path] = (after_stat.st_mtime_ns, after_stat.st_size, retry_compact)
        dirty = True

    if len(cache) != len(seen):
        stale_paths = [cached_path for cached_path in cache if cached_path not in seen]
        for stale_path in stale_paths:
            cache.pop(stale_path, None)
        if stale_paths:
            dirty = True

    if not dirty:
        return current_by_id, current_paths_by_id
    return _rebuild_indexes(cache)


def _rebuild_indexes(
    cache: dict[Path, CachedCompactEntry],
) -> tuple[dict[str, MemoryCompact], dict[str, tuple[Path, ...]]]:
    """Rebuild deduplicated compact and file-path indexes from cached records.

    Args:
        cache: Path-keyed stat and parsed entity cache.

    Returns:
        Tuple of ``(compacts_by_id, matching_paths_by_id)`` maps.
    """
    compacts_by_id: dict[str, MemoryCompact] = {}
    paths_accum: dict[str, list[Path]] = {}
    for path in sorted(cache):
        _, _, compact = cache[path]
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


def _note_paths(base_dir: Path) -> list[Path]:
    """List all Markdown note paths under the configured Memory Compact directory.

    Args:
        base_dir: Base directory for Memory Compact notes.

    Returns:
        Sorted list of Markdown note paths.
    """
    if not base_dir.exists():
        return []
    return sorted(base_dir.rglob(f"*{NOTE_SUFFIX}"))


def _compact_sort_key(compact: MemoryCompact) -> tuple[datetime, datetime]:
    """Build a chronological sort key ordering compacts by update and creation time.

    Args:
        compact: Memory Compact entity to order.

    Returns:
        Tuple of ``(updated_at, created_at)`` timestamps.
    """
    return compact.updated_at, compact.created_at
