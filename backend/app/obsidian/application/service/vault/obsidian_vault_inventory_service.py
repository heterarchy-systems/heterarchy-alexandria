"""Bounded source-snapshot application service for Obsidian vaults."""

from __future__ import annotations

import pickle
import time
from functools import partial
from pathlib import Path

import anyio
import anyio.to_thread

from app.obsidian.application.notes.obsidian_note_indexer import (
    note_snapshot_payload_from_path,
)
from app.obsidian.domain.contracts.obsidian_contracts import (
    ObsidianNoteIndex,
)
from app.obsidian.domain.entities.obsidian_note import (
    ObsidianVaultSourceSnapshot,
)
from app.obsidian.domain.policies.obsidian_source_scan_policy import (
    DEFAULT_SOURCE_SCAN_MAX_ENTRIES,
    DEFAULT_SOURCE_SCAN_MAX_ERRORS,
    DEFAULT_SOURCE_SCAN_MAX_FILE_BYTES,
    DEFAULT_SOURCE_SCAN_MAX_TOTAL_BYTES,
)
from app.obsidian.infrastructure.markdown.paths import (
    DiscoveredNotePathValidator,
    resolve_note_path,
    scan_managed_markdown_paths,
)
from app.obsidian.infrastructure.obsidian_vault_config_store import (
    ObsidianVaultConfigStore,
)
from app.shared.exceptions.obsidian_exceptions import ObsidianValidationError

# Re-parsing the whole vault cost ~3.5 s on every id-lookup miss (4,515 notes,
# 2026-12-19), so unchanged files replay their last payload. Payloads are stored
# pickled so each snapshot hands out fresh objects, and the stat signature covers
# inode and ctime so an atomic replace or an in-place rewrite always invalidates.
type _StatSignature = tuple[int, int, int, int]
_payload_cache: dict[tuple[Path, str], tuple[_StatSignature, bytes]] = {}
# A file written within timestamp granularity of its stat can be rewritten again
# without changing the signature, so only files that have been quiet are cached.
_RACY_WRITE_MARGIN_NS = 2_000_000_000


class ObsidianVaultInventoryService:
    """Read bounded managed Markdown source snapshots without using the PostgreSQL index."""

    def __init__(self, vault_config_store: ObsidianVaultConfigStore) -> None:
        """Create the inventory service.

        Args:
            vault_config_store: Runtime vault location provider.
        """
        self._vault_config_store = vault_config_store

    async def source_snapshot(
        self,
        max_notes: int,
        *,
        max_entries: int = DEFAULT_SOURCE_SCAN_MAX_ENTRIES,
        max_total_bytes: int = DEFAULT_SOURCE_SCAN_MAX_TOTAL_BYTES,
        max_file_bytes: int = DEFAULT_SOURCE_SCAN_MAX_FILE_BYTES,
        max_errors: int = DEFAULT_SOURCE_SCAN_MAX_ERRORS,
    ) -> ObsidianVaultSourceSnapshot:
        """Read a bounded source snapshot without touching the rebuildable index.

        Filesystem discovery reuses the existing managed-path scanner. The
        ``max_notes`` ceiling bounds canonical Markdown parsing and marks the
        snapshot incomplete when discovery finds more candidates than the
        caller allowed. A snapshot with any source error is also incomplete;
        callers must not infer uniqueness or absence from it.

        Args:
            max_notes: Maximum number of discovered Markdown files to parse.
            max_entries: Maximum filesystem entries traversed.
            max_total_bytes: Maximum aggregate Markdown bytes observed.
            max_file_bytes: Maximum bytes read from one Markdown source.
            max_errors: Maximum bounded source error codes retained.

        Returns:
            Typed source snapshot with completeness and safe error codes.
        """
        if (
            min(
                max_notes,
                max_entries,
                max_total_bytes,
                max_file_bytes,
                max_errors,
            )
            <= 0
        ):
            raise ObsidianValidationError(
                "source snapshot limits must be greater than zero"
            )
        config = self._vault_config_store.current()
        return await anyio.to_thread.run_sync(
            func=partial(
                _source_snapshot_sync,
                vault_path=config.vault_path,
                alexandria_root=config.alexandria_root,
                max_notes=max_notes,
                max_entries=max_entries,
                max_total_bytes=max_total_bytes,
                max_file_bytes=max_file_bytes,
                max_errors=max_errors,
            ),
            limiter=anyio.to_thread.current_default_thread_limiter(),
        )


def _scope_path(
    vault_path: Path,
    alexandria_root: str,
    scope_path: str | None,
) -> Path:
    scope = alexandria_root if scope_path is None else scope_path
    return resolve_note_path(vault_path=vault_path, relative_path=scope)


def _source_snapshot_sync(
    vault_path: Path,
    alexandria_root: str,
    max_notes: int,
    max_entries: int,
    max_total_bytes: int,
    max_file_bytes: int,
    max_errors: int,
) -> ObsidianVaultSourceSnapshot:
    """Discover and parse one bounded source snapshot in one worker."""
    root = _scope_path(
        vault_path=vault_path,
        alexandria_root=alexandria_root,
        scope_path=None,
    )
    if not root.exists():
        return ObsidianVaultSourceSnapshot(
            notes=(),
            complete=False,
            scanned_paths=0,
            errors=("SOURCE_UNAVAILABLE",),
        )
    managed_root = resolve_note_path(
        vault_path=vault_path, relative_path=alexandria_root
    )
    scan = scan_managed_markdown_paths(
        scan_root=root,
        managed_root=managed_root,
        max_entries=max_entries,
        max_files=max_notes,
        max_total_bytes=max_total_bytes,
        max_file_bytes=max_file_bytes,
        max_errors=max_errors,
    )
    errors = list(scan.errors)
    bounded_paths = scan.paths
    notes: list[ObsidianNoteIndex] = []
    global _payload_cache
    previous = _payload_cache
    current: dict[tuple[Path, str], tuple[_StatSignature, bytes]] = {}
    validator = DiscoveredNotePathValidator(vault_path, alexandria_root)
    for discovered in bounded_paths:
        try:
            path = validator.validate(discovered)
            relative_path = str(path.relative_to(vault_path))
            # Signature is taken before the read: a concurrent write then leaves
            # a stale signature behind and the next scan re-parses.
            stat = path.stat()
            signature = (stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
            cached = previous.get((path, relative_path))
            if cached is not None and cached[0] == signature:
                blob = cached[1]
            else:
                blob = pickle.dumps(
                    note_snapshot_payload_from_path(
                        path=path,
                        relative_path=relative_path,
                        max_source_bytes=max_file_bytes,
                    )
                )
            if time.time_ns() - stat.st_mtime_ns > _RACY_WRITE_MARGIN_NS:
                current[(path, relative_path)] = (signature, blob)
            payload: ObsidianNoteIndex | None = pickle.loads(blob)
        except ObsidianValidationError as exc:
            _append_source_error(
                errors=errors,
                error=_source_validation_error_code(exc),
                max_errors=max_errors,
            )
            continue
        except OSError, UnicodeError:
            _append_source_error(
                errors=errors, error="SOURCE_READ_FAILED", max_errors=max_errors
            )
            continue
        except ValueError as exc:
            _append_source_error(
                errors=errors,
                error="SOURCE_SCAN_LIMIT_EXCEEDED"
                if "SOURCE_SCAN_LIMIT_EXCEEDED" in str(exc)
                else "FRONTMATTER_PARSE_ERROR",
                max_errors=max_errors,
            )
            continue
        if payload is not None:
            notes.append(payload)
    _payload_cache = current
    return ObsidianVaultSourceSnapshot(
        notes=tuple(notes),
        complete=scan.complete and not errors,
        scanned_paths=len(bounded_paths),
        errors=tuple(errors),
        entries_seen=scan.entries_seen,
        total_bytes=scan.total_bytes,
    )


def _source_validation_error_code(error: ObsidianValidationError) -> str:
    """Map path-validation failures to bounded, secret-free scan codes.

    Args:
        error: Validation error raised during discovered path resolution.

    Returns:
        Sanitized machine-readable source scan error code.
    """
    if "PATH_SECURITY_VIOLATION" in str(error):
        return "PATH_SECURITY_VIOLATION"
    return "SOURCE_VALIDATION_FAILED"


def _append_source_error(errors: list[str], error: str, max_errors: int) -> None:
    """Retain bounded source diagnostics without unbounded error growth."""
    if len(errors) < max_errors:
        errors.append(error)
