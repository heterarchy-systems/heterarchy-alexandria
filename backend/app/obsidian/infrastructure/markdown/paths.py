"""Filesystem path helpers for Obsidian vault access."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from itertools import islice
from os import scandir, stat_result
from pathlib import Path
from stat import S_ISREG
from unicodedata import normalize

from app.shared.exceptions.obsidian_exceptions import ObsidianValidationError

NOTE_SUFFIX = ".md"
_SAFE_FILENAME_PATTERN = re.compile(r"[^A-Za-z0-9가-힣._ -]+")


@dataclass(frozen=True, slots=True)
class ManagedMarkdownScan:
    """Bounded managed-Markdown discovery result."""

    paths: tuple[Path, ...]
    entries_seen: int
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
    max_errors: int,
) -> ManagedMarkdownScan:
    """Enumerate bounded Markdown paths. The reader checks bytes at validation time."""
    if min(max_entries, max_files, max_errors) <= 0:
        raise ValueError("bounded Markdown scan limits must be greater than zero")
    paths: list[Path] = []
    errors: list[str] = []
    entries_seen = 0

    def scan_result(limit_exceeded: bool) -> ManagedMarkdownScan:
        if limit_exceeded:
            _append_bounded_scan_error(errors, "SOURCE_SCAN_LIMIT_EXCEEDED", max_errors)
        return ManagedMarkdownScan(
            paths=tuple(paths),
            entries_seen=entries_seen,
            complete=not errors,
            errors=tuple(errors),
        )

    pending: list[Path] = [root]
    while pending:
        current = pending.pop()
        remaining_entries = max_entries - entries_seen
        if current.is_file() or current.is_symlink():
            entries = [(str(current), current.is_dir())]
        else:
            try:
                # Path.iterdir() materializes the whole directory before slicing.
                with scandir(current) as children:
                    entries = [
                        (entry.path, entry.is_dir())
                        for entry in islice(children, remaining_entries + 1)
                    ]
            except OSError:
                _append_bounded_scan_error(
                    errors, "SOURCE_DISCOVERY_FAILED", max_errors
                )
                continue
        if len(entries) > remaining_entries:
            entries_seen += len(entries)
            return scan_result(limit_exceeded=True)
        entries.sort()
        for entry_path, is_directory in entries:
            entries_seen += 1
            candidate = Path(entry_path)
            if is_directory:
                if candidate.name.startswith("."):
                    continue
                if candidate.is_symlink():
                    _append_bounded_scan_error(
                        errors, "PATH_SECURITY_VIOLATION", max_errors
                    )
                else:
                    pending.append(candidate)
                continue
            if candidate.suffix != NOTE_SUFFIX:
                continue
            if len(paths) >= max_files:
                return scan_result(limit_exceeded=True)
            paths.append(candidate)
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
            ObsidianValidationError: If the candidate is not a regular file under the root.
        """
        return self.validate_with_stat(candidate)[0]

    def validate_with_stat(self, candidate: Path) -> tuple[Path, stat_result]:
        """Return the validated path and the same non-following stat used to check it."""
        parent = candidate.parent
        if parent not in self._resolved_parents:
            self._resolved_parents[parent] = self._resolve_parent(parent)
        resolved_parent = self._resolved_parents[parent]
        if resolved_parent is None:
            raise ObsidianValidationError(
                "PATH_SECURITY_VIOLATION: managed notes cannot use symlinks"
            )
        stat = candidate.lstat()
        if not S_ISREG(stat.st_mode):
            raise ObsidianValidationError(
                "PATH_SECURITY_VIOLATION: managed notes must be regular files"
            )
        return resolved_parent / candidate.name, stat

    def _resolve_parent(self, parent: Path) -> Path | None:
        """Resolve one directory, or return None when a component is a symlink."""
        if _has_symlink_component(self._root, parent):
            return None
        resolved = parent.resolve(strict=True)
        if not resolved.is_relative_to(self._vault) or not resolved.is_relative_to(
            self._root
        ):
            raise ObsidianValidationError(
                "PATH_SECURITY_VIOLATION: managed note escaped the vault root"
            )
        return resolved


def validate_discovered_note_path(
    vault_path: str | Path,
    managed_root: str | Path,
    candidate: Path,
) -> Path:
    """Reject one symlinked or escaped Markdown file found during a vault scan.

    Raises:
        ObsidianValidationError: If the candidate is not a regular file under the root.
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
