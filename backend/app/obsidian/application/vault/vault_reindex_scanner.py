"""Off-loop filesystem scanning and incremental change detection for vault reindex."""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from app.obsidian.application.notes.lifecycle.obsidian_context_reindex_manifest import (
    ContextReindexCandidate,
)
from app.obsidian.application.notes.obsidian_note_indexer import read_source_text
from app.obsidian.domain.contracts.obsidian_contracts import ObsidianNoteIndex
from app.obsidian.domain.repositories.index import (
    ObsidianIncrementalDocumentState,
)
from app.obsidian.infrastructure.markdown.paths import (
    NOTE_SUFFIX,
    canonical_relative_path,
    resolve_note_path,
    resolve_vault_path,
    validate_discovered_note_path,
)
from app.shared.compute.native_text_hashing import (
    TextHashInput,
    create_native_text_hash_batcher,
)
from app.shared.exceptions.obsidian_exceptions import (
    ObsidianIndexWriteError,
    ObsidianValidationError,
)
from app.shared.types.types_convert_utils import aware_utc_datetime

_STAT_CLEAN_SAFETY_WINDOW = timedelta(seconds=2)
_HASH_BATCH_MAX_ITEMS = 1_024
_HASH_BATCH_MAX_BYTES = 32 * 1024 * 1024


@dataclass(frozen=True, slots=True, kw_only=True)
class VaultScanError:
    """One per-file error observed during off-loop vault scanning."""

    relative_path: str
    context_id: str | None
    error: OSError | ValueError | ObsidianIndexWriteError | ObsidianValidationError


@dataclass(frozen=True, slots=True, kw_only=True)
class VaultScanOutcome:
    """Immutable result returned by one off-loop vault scan."""

    files_seen: int
    seen_paths: frozenset[str]
    parsed_candidates: tuple[ContextReindexCandidate, ...]
    unchanged_states: tuple[ObsidianIncrementalDocumentState, ...]
    unmanaged_paths: tuple[str, ...]
    errors: tuple[VaultScanError, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class _DiscoveredMarkdownEntry:
    """Single Markdown file candidate observed during directory traversal."""

    path: Path
    relative_path: str
    stat_result: os.stat_result | None
    is_symlink: bool


@dataclass(frozen=True, slots=True, kw_only=True)
class _HashVerifyTarget:
    """Previously indexed file requiring fast hash verification."""

    path: Path
    relative_path: str
    previous: ObsidianIncrementalDocumentState


class VaultReindexScanner:
    """Scan managed vault files off the event loop and skip unchanged notes."""

    def __init__(
        self,
        *,
        note_indexer: Callable[[Path, str, str], ObsidianNoteIndex | None],
        note_id_from_existing_file: Callable[[Path], str | None],
    ) -> None:
        """Bind note parsing and safe frontmatter-id callbacks.

        Args:
            note_indexer: Full Markdown note parser invoked for new/changed files.
            note_id_from_existing_file: Safe frontmatter identifier reader for errors.
        """
        self._note_indexer = note_indexer
        self._note_id_from_existing_file = note_id_from_existing_file

    def scan(
        self,
        *,
        vault_path: Path,
        alexandria_root: str,
        root: Path,
        previous_by_path: Mapping[str, ObsidianIncrementalDocumentState],
    ) -> VaultScanOutcome:
        """Discover, classify, hash-verify, and selectively parse vault notes.

        Args:
            vault_path: Configured Obsidian vault root.
            alexandria_root: Configured managed Alexandria root.
            root: Resolved managed scan root.
            previous_by_path: Previously indexed document states keyed by path.

        Returns:
            Immutable scan outcome separating unchanged, parsed, unmanaged,
            and errored files.
        """
        resolved_vault = resolve_vault_path(vault_path)
        resolved_root = resolve_note_path(resolved_vault, alexandria_root)
        entries = self._discover_entries(
            resolved_vault=resolved_vault,
            resolved_root=resolved_root,
            root=root,
        )
        (
            parse_targets,
            hash_targets,
            unchanged_states,
            seen_paths,
            errors,
        ) = self._classify_entries(
            entries=entries,
            vault_path=vault_path,
            alexandria_root=alexandria_root,
            previous_by_path=previous_by_path,
        )
        if hash_targets:
            changed_from_hash, verified_unchanged, hash_errors = (
                self._verify_hashed_targets(hash_targets)
            )
            parse_targets.extend(changed_from_hash)
            unchanged_states.extend(verified_unchanged)
            errors.extend(hash_errors)
        parsed_candidates, unmanaged_paths, parse_errors = self._parse_targets(
            parse_targets=parse_targets,
            alexandria_root=alexandria_root,
        )
        errors.extend(parse_errors)
        return VaultScanOutcome(
            files_seen=len(entries),
            seen_paths=frozenset(seen_paths),
            parsed_candidates=tuple(parsed_candidates),
            unchanged_states=tuple(unchanged_states),
            unmanaged_paths=tuple(unmanaged_paths),
            errors=tuple(errors),
        )

    def _discover_entries(
        self,
        *,
        resolved_vault: Path,
        resolved_root: Path,
        root: Path,
    ) -> list[_DiscoveredMarkdownEntry]:
        """Traverse visible managed directories and collect Markdown entries.

        Args:
            resolved_vault: Canonical resolved vault root path.
            resolved_root: Canonical resolved managed root path.
            root: Configured scan root path.

        Returns:
            Deterministically sorted discovered Markdown entries.
        """
        if root.is_file():
            if root.suffix != NOTE_SUFFIX:
                return []
            is_symlink = root.is_symlink()
            stat_result: os.stat_result | None = None
            if not is_symlink:
                try:
                    stat_result = resolved_root.stat()
                except OSError:
                    stat_result = None
            return [
                _DiscoveredMarkdownEntry(
                    path=resolved_root,
                    relative_path=str(resolved_root.relative_to(resolved_vault)),
                    stat_result=stat_result,
                    is_symlink=is_symlink,
                )
            ]
        entries: list[_DiscoveredMarkdownEntry] = []
        pending_dirs: list[Path] = [resolved_root]
        while pending_dirs:
            current_dir = pending_dirs.pop()
            with os.scandir(current_dir) as directory_entries:
                for entry in directory_entries:
                    is_symlink = entry.is_symlink()
                    if not is_symlink and entry.is_dir(follow_symlinks=False):
                        if not entry.name.startswith("."):
                            pending_dirs.append(Path(entry.path))
                        continue
                    if not entry.name.endswith(NOTE_SUFFIX):
                        continue
                    if is_symlink:
                        if entry.is_file(follow_symlinks=True):
                            entry_path = Path(entry.path)
                            entries.append(
                                _DiscoveredMarkdownEntry(
                                    path=entry_path,
                                    relative_path=str(
                                        entry_path.relative_to(resolved_vault)
                                    ),
                                    stat_result=None,
                                    is_symlink=True,
                                )
                            )
                        continue
                    if not entry.is_file(follow_symlinks=False):
                        continue
                    entry_path = Path(entry.path)
                    try:
                        entry_stat: os.stat_result | None = entry.stat(
                            follow_symlinks=False
                        )
                    except OSError:
                        entry_stat = None
                    entries.append(
                        _DiscoveredMarkdownEntry(
                            path=entry_path,
                            relative_path=str(entry_path.relative_to(resolved_vault)),
                            stat_result=entry_stat,
                            is_symlink=False,
                        )
                    )
        entries.sort(key=lambda item: item.path)
        return entries

    def _classify_entries(
        self,
        *,
        entries: list[_DiscoveredMarkdownEntry],
        vault_path: Path,
        alexandria_root: str,
        previous_by_path: Mapping[str, ObsidianIncrementalDocumentState],
    ) -> tuple[
        list[tuple[Path, str]],
        list[_HashVerifyTarget],
        list[ObsidianIncrementalDocumentState],
        set[str],
        list[VaultScanError],
    ]:
        """Classify discovered entries into unchanged, hash-check, parse, or error.

        Args:
            entries: Sorted discovered Markdown file entries.
            vault_path: Configured Obsidian vault root.
            alexandria_root: Configured managed Alexandria root.
            previous_by_path: Previously indexed document states keyed by path.

        Returns:
            Tuple of parse targets, hash targets, stat-clean states, seen paths,
            and classification errors.
        """
        paths_by_logical_identity: dict[str, list[Path]] = {}
        for entry in entries:
            logical_relative_path = canonical_relative_path(entry.relative_path)
            paths_by_logical_identity.setdefault(logical_relative_path, []).append(
                entry.path
            )
        colliding_paths = {
            logical_path
            for logical_path, physical_paths in paths_by_logical_identity.items()
            if len(physical_paths) > 1
        }
        parse_targets: list[tuple[Path, str]] = []
        hash_targets: list[_HashVerifyTarget] = []
        unchanged_states: list[ObsidianIncrementalDocumentState] = []
        seen_paths: set[str] = set()
        errors: list[VaultScanError] = []
        for entry in entries:
            logical_relative_path = canonical_relative_path(entry.relative_path)
            if logical_relative_path in colliding_paths:
                errors.append(
                    VaultScanError(
                        relative_path=entry.relative_path,
                        context_id=self._note_id_from_existing_file(entry.path),
                        error=ObsidianValidationError(
                            "CANONICAL_PATH_COLLISION: multiple physical Markdown "
                            f"paths normalize to {entry.relative_path}"
                        ),
                    )
                )
                continue
            seen_paths.add(entry.relative_path)
            if entry.is_symlink:
                try:
                    validate_discovered_note_path(
                        vault_path=vault_path,
                        managed_root=alexandria_root,
                        candidate=entry.path,
                    )
                except (OSError, ObsidianValidationError) as exc:
                    errors.append(
                        VaultScanError(
                            relative_path=entry.relative_path,
                            context_id=self._note_id_from_existing_file(entry.path),
                            error=exc,
                        )
                    )
                continue
            previous = previous_by_path.get(entry.relative_path)
            if (
                previous is None
                or not previous.chunk_hashes
                or entry.stat_result is None
                or entry.stat_result.st_size != previous.size_bytes
            ):
                parse_targets.append((entry.path, entry.relative_path))
                continue
            stat_modified_at = aware_utc_datetime(
                datetime.fromtimestamp(entry.stat_result.st_mtime, tz=UTC)
            )
            if _is_stat_clean(previous=previous, stat_modified_at=stat_modified_at):
                unchanged_states.append(previous)
                continue
            hash_targets.append(
                _HashVerifyTarget(
                    path=entry.path,
                    relative_path=entry.relative_path,
                    previous=previous,
                )
            )
        return parse_targets, hash_targets, unchanged_states, seen_paths, errors

    def _verify_hashed_targets(
        self,
        hash_targets: list[_HashVerifyTarget],
    ) -> tuple[
        list[tuple[Path, str]],
        list[ObsidianIncrementalDocumentState],
        list[VaultScanError],
    ]:
        """Batch-hash same-size candidates via the Rust hashing authority.

        Args:
            hash_targets: Previously indexed files requiring content hash verification.

        Returns:
            Tuple of changed parse targets, verified unchanged states, and read errors.
        """
        changed_targets: list[tuple[Path, str]] = []
        unchanged_states: list[ObsidianIncrementalDocumentState] = []
        errors: list[VaultScanError] = []
        hasher = create_native_text_hash_batcher()
        batch_targets: list[_HashVerifyTarget] = []
        batch_inputs: list[TextHashInput] = []
        batch_bytes = 0

        def flush_batch() -> None:
            if not batch_inputs:
                return
            results = hasher.hash_texts(tuple(batch_inputs))
            for target, result in zip(batch_targets, results, strict=True):
                if result.content_hash == target.previous.source_hash:
                    unchanged_states.append(target.previous)
                else:
                    changed_targets.append((target.path, target.relative_path))
            batch_targets.clear()
            batch_inputs.clear()

        for target in hash_targets:
            try:
                text = read_source_text(target.path, max_source_bytes=None)
            except (OSError, ValueError) as exc:
                errors.append(
                    VaultScanError(
                        relative_path=target.relative_path,
                        context_id=self._note_id_from_existing_file(target.path),
                        error=exc,
                    )
                )
                continue
            encoded_len = len(text.encode("utf-8"))
            if batch_inputs and (
                len(batch_inputs) >= _HASH_BATCH_MAX_ITEMS
                or batch_bytes + encoded_len > _HASH_BATCH_MAX_BYTES
            ):
                flush_batch()
                batch_bytes = 0
            batch_targets.append(target)
            batch_inputs.append(
                TextHashInput(
                    document_id=target.previous.note_id,
                    relative_path=target.relative_path,
                    text=text,
                )
            )
            batch_bytes += encoded_len
        flush_batch()
        return changed_targets, unchanged_states, errors

    def _parse_targets(
        self,
        *,
        parse_targets: list[tuple[Path, str]],
        alexandria_root: str,
    ) -> tuple[list[ContextReindexCandidate], list[str], list[VaultScanError]]:
        """Run full Markdown parsing, chunking, and edge building on changed files.

        Args:
            parse_targets: New or modified (path, relative_path) pairs.
            alexandria_root: Configured managed Alexandria root.

        Returns:
            Tuple of parsed candidates, unmanaged paths, and per-file errors.
        """
        candidates: list[ContextReindexCandidate] = []
        unmanaged_paths: list[str] = []
        errors: list[VaultScanError] = []
        for path, relative_path in parse_targets:
            try:
                payload = self._note_indexer(path, relative_path, alexandria_root)
                if payload is None:
                    unmanaged_paths.append(relative_path)
                else:
                    candidates.append(
                        ContextReindexCandidate(path=path, payload=payload)
                    )
            except (
                OSError,
                ValueError,
                ObsidianIndexWriteError,
                ObsidianValidationError,
            ) as exc:
                errors.append(
                    VaultScanError(
                        relative_path=relative_path,
                        context_id=self._note_id_from_existing_file(path),
                        error=exc,
                    )
                )
        return candidates, unmanaged_paths, errors


def _is_stat_clean(
    *,
    previous: ObsidianIncrementalDocumentState,
    stat_modified_at: datetime,
) -> bool:
    """Return whether file stat metadata proves the content is unchanged.

    Guards against same-tick / same-microsecond rewrites by requiring a safety
    margin between the persisted ``modified_at`` and ``indexed_at`` timestamps.

    Args:
        previous: Previously persisted incremental document metadata.
        stat_modified_at: Current filesystem mtime normalized to UTC microseconds.

    Returns:
        True only when the timestamp matches and is outside the racy-mtime window.
    """
    return (
        stat_modified_at == previous.modified_at
        and (previous.indexed_at - previous.modified_at) >= _STAT_CLEAN_SAFETY_WINDOW
    )
