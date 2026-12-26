"""Filesystem path helpers for Obsidian vault access."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from itertools import islice
from pathlib import Path
from stat import S_ISLNK
from unicodedata import normalize

from app.shared.exceptions.obsidian_exceptions import ObsidianValidationError

NOTE_SUFFIX = ".md"
_SAFE_FILENAME_PATTERN = re.compile(r"[^A-Za-z0-9가-힣._ -]+")


@dataclass(frozen=True, slots=True)
class ManagedMarkdownScan:
    """Bounded managed-Markdown discovery result."""

    paths: tuple[Path, ...]
    entries_seen: int
    total_bytes: int
    complete: bool
    errors: tuple[str, ...] = field(default_factory=tuple)

    def __post_init__(self) -> None:
        """Normalize scan collections to immutable values."""
        object.__setattr__(self, "paths", tuple(self.paths))
        object.__setattr__(self, "errors", tuple(self.errors))


def canonical_relative_path(relative_path: str | Path) -> str:
    """Return the OS-independent logical identity for a vault-relative path.

    Args:
        relative_path: Physical or client-supplied vault-relative path.
    """
    return normalize("NFC", str(relative_path).replace("\\", "/"))


def resolve_vault_path(vault_path: str | Path) -> Path:
    """Resolve an Obsidian vault root path."""
    vault = Path(vault_path).expanduser()
    if not vault.is_absolute():
        vault = Path.cwd() / vault
    return vault.resolve()


def safe_relative_path(relative_path: str | Path) -> Path:
    """Validate a vault-relative path."""
    relative = Path(relative_path)
    if relative.is_absolute() or ".." in relative.parts:
        raise ObsidianValidationError("Obsidian path must stay inside the vault")
    return relative


def resolve_note_path(vault_path: str | Path, relative_path: str | Path) -> Path:
    """Resolve one safe note path inside a vault."""
    vault = resolve_vault_path(vault_path)
    relative = safe_relative_path(relative_path)
    target = (vault / relative).resolve()
    if vault not in target.parents and target != vault:
        raise ObsidianValidationError("Obsidian path escaped the vault")
    return target


def scan_managed_markdown_paths(
    root: Path,
    *,
    max_entries: int,
    max_files: int,
    max_total_bytes: int,
    max_file_bytes: int,
    max_errors: int,
) -> ManagedMarkdownScan:
    """Discover managed Markdown with explicit traversal and byte ceilings.

    It does not materialize an unbounded recursive path list and never follows
    a symlink directory.
    """
    if (
        min(
            max_entries,
            max_files,
            max_total_bytes,
            max_file_bytes,
            max_errors,
        )
        <= 0
    ):
        raise ValueError("bounded Markdown scan limits must be greater than zero")
    paths: list[Path] = []
    errors: list[str] = []
    entries_seen = 0
    total_bytes = 0

    def scan_result(limit_exceeded: bool) -> ManagedMarkdownScan:
        if limit_exceeded:
            _append_bounded_scan_error(errors, "SOURCE_SCAN_LIMIT_EXCEEDED", max_errors)
        return ManagedMarkdownScan(
            paths=tuple(paths),
            entries_seen=entries_seen,
            total_bytes=total_bytes,
            complete=not errors,
            errors=tuple(errors),
        )

    pending: list[Path] = [root]
    while pending:
        current = pending.pop()
        remaining_entries = max_entries - entries_seen
        if current.is_file() or current.is_symlink():
            entries = [current]
        else:
            try:
                entries = list(islice(current.iterdir(), remaining_entries + 1))
            except OSError:
                _append_bounded_scan_error(
                    errors, "SOURCE_DISCOVERY_FAILED", max_errors
                )
                continue
        if len(entries) > remaining_entries:
            entries_seen += len(entries)
            return scan_result(limit_exceeded=True)
        entries.sort(key=str)
        for candidate in entries:
            entries_seen += 1
            if candidate.is_dir():
                if not _is_visible_directory(root, candidate):
                    continue
                if candidate.is_symlink():
                    _append_bounded_scan_error(
                        errors, "PATH_SECURITY_VIOLATION", max_errors
                    )
                else:
                    pending.append(candidate)
                continue
            if candidate.suffix != NOTE_SUFFIX or not _is_visible_managed_path(
                root,
                candidate,
            ):
                continue
            try:
                file_bytes = candidate.stat().st_size
            except OSError:
                _append_bounded_scan_error(errors, "SOURCE_READ_FAILED", max_errors)
                continue
            if (
                file_bytes > max_file_bytes
                or total_bytes + file_bytes > max_total_bytes
                or len(paths) >= max_files
            ):
                return scan_result(limit_exceeded=True)
            paths.append(candidate)
            total_bytes += file_bytes
    paths.sort(key=str)
    return scan_result(limit_exceeded=False)


def _append_bounded_scan_error(
    errors: list[str],
    error: str,
    max_errors: int,
) -> None:
    """Append one scan code without unbounded diagnostic growth."""
    if len(errors) < max_errors:
        errors.append(error)


def _is_visible_managed_path(managed_root: Path, candidate: Path) -> bool:
    try:
        relative = candidate.relative_to(managed_root)
    except ValueError:
        return False
    return not any(part.startswith(".") for part in relative.parts[:-1])


def _is_visible_directory(managed_root: Path, candidate: Path) -> bool:
    """Return whether a discovered directory is inside visible managed state."""
    try:
        relative = candidate.relative_to(managed_root)
    except ValueError:
        return False
    return not any(part.startswith(".") for part in relative.parts)


class DiscoveredNotePathValidator:
    """Reject symlinked or escaped Markdown files found during one vault scan.

    Each parent directory is resolved once per validator, so a scan pays one
    directory check per folder instead of one per note (2.5 of 8.9 s profiled
    on the 4,515-note vault, 2026-12-19).
    """

    def __init__(self, vault_path: str | Path, managed_root: str | Path) -> None:
        self._vault = resolve_vault_path(vault_path)
        self._root = resolve_note_path(self._vault, managed_root)
        self._resolved_parents: dict[Path, Path | None] = {}

    def validate(self, candidate: Path) -> Path:
        """Return the canonical path of one discovered Markdown file.

        Raises:
            ObsidianValidationError: If the candidate uses a symlink or escapes a root.
        """
        parent = candidate.parent
        if parent not in self._resolved_parents:
            self._resolved_parents[parent] = self._resolve_parent(parent)
        resolved_parent = self._resolved_parents[parent]
        if resolved_parent is None or S_ISLNK(candidate.lstat().st_mode):
            raise ObsidianValidationError(
                "PATH_SECURITY_VIOLATION: managed notes cannot use symlinks"
            )
        containing = (resolved_parent, *resolved_parent.parents)
        if self._vault not in containing or self._root not in containing:
            raise ObsidianValidationError(
                "PATH_SECURITY_VIOLATION: managed note escaped the vault root"
            )
        return resolved_parent / candidate.name

    def _resolve_parent(self, parent: Path) -> Path | None:
        """Resolve one directory, or return None when a component is a symlink."""
        if _has_symlink_component(self._root, parent):
            return None
        return parent.resolve(strict=True)


def validate_discovered_note_path(
    vault_path: str | Path,
    managed_root: str | Path,
    candidate: Path,
) -> Path:
    """Reject one symlinked or escaped Markdown file found during a vault scan.

    Raises:
        ObsidianValidationError: If the candidate uses a symlink or escapes a root.
    """
    return DiscoveredNotePathValidator(vault_path, managed_root).validate(candidate)


def _has_symlink_component(root: Path, candidate: Path) -> bool:
    """Return whether any path component below the root is a symlink."""
    try:
        relative = candidate.relative_to(root)
    except ValueError:
        return True
    current = root
    for part in relative.parts:
        current = current / part
        if current.is_symlink():
            return True
    return False


def safe_filename(title: str) -> str:
    """Return a filesystem-friendly Markdown filename for a note title."""
    cleaned = _SAFE_FILENAME_PATTERN.sub("", title).strip(" .")
    filename = cleaned or "Untitled"
    if not filename.endswith(NOTE_SUFFIX):
        filename = f"{filename}{NOTE_SUFFIX}"
    return filename
