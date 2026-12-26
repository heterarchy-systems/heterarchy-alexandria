"""Bounded source-snapshot application service for Obsidian vaults."""

from __future__ import annotations

import pickle
import time
from dataclasses import dataclass
from functools import partial
from pathlib import Path

import anyio
from anyio.lowlevel import RunVar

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
    ObsidianVaultConfig,
    ObsidianVaultConfigStore,
)
from app.shared.exceptions.obsidian_exceptions import ObsidianValidationError
from app.shared.infrastructure.critical_task import run_critical_sync

# Re-parsing the whole vault cost ~3.5 s on every id-lookup miss (4,515 notes,
# 2026-12-19), so unchanged files replay their last payload. Payloads are stored
# pickled so each snapshot hands out fresh objects, and the stat signature covers
# inode and ctime so an atomic replace or an in-place rewrite always invalidates.
type _StatSignature = tuple[int, int, int, int]
type _CachedSource = tuple[_StatSignature, str | None, bytes | None]
# A file written within timestamp granularity of its stat can be rewritten again
# without changing the signature, so only files that have been quiet are cached.
_RACY_WRITE_MARGIN_NS = 2_000_000_000


@dataclass(frozen=True, slots=True)
class _EmptyScan:
    """Evidence available only to readers already waiting when discovery began."""

    started_ns: int
    config: ObsidianVaultConfig
    limits: tuple[int, int, int, int, int]
    result: ObsidianVaultSourceSnapshot


class _ScanState:
    """Share parsed files per event loop, rechecking disk for each admitted scan."""

    def __init__(self) -> None:
        self.lock = anyio.Lock()
        self.empty: _EmptyScan | None = None
        self.payloads: dict[tuple[Path, Path], _CachedSource] = {}


_scan_state = RunVar[_ScanState]("obsidian_scan_state")


class ObsidianVaultInventoryService:
    """Read bounded managed Markdown source snapshots without using the PostgreSQL index."""

    def __init__(self, vault_config_store: ObsidianVaultConfigStore) -> None:
        self._vault_config_store = vault_config_store

    async def source_snapshot(
        self,
        max_notes: int,
        note_id: str | None = None,
        *,
        max_entries: int = DEFAULT_SOURCE_SCAN_MAX_ENTRIES,
        max_total_bytes: int = DEFAULT_SOURCE_SCAN_MAX_TOTAL_BYTES,
        max_file_bytes: int = DEFAULT_SOURCE_SCAN_MAX_FILE_BYTES,
        max_errors: int = DEFAULT_SOURCE_SCAN_MAX_ERRORS,
    ) -> ObsidianVaultSourceSnapshot:
        """Read a bounded source snapshot without touching the rebuildable index.

        Waiting ID lookups may share a complete scan started after they arrived.
        A note_id limits returned bodies but never skips discovery or error checks.
        A snapshot that exceeds ``max_notes`` or meets any source error is
        incomplete: callers must not infer uniqueness or absence from it.
        """
        if (
            min(max_notes, max_entries, max_total_bytes, max_file_bytes, max_errors)
            <= 0
        ):
            raise ObsidianValidationError(
                "source snapshot limits must be greater than zero"
            )
        state = _scan_state.get(None)
        if state is None:
            state = _ScanState()
            _scan_state.set(state)
        requested_ns = time.monotonic_ns()
        async with state.lock:
            return await run_critical_sync(
                partial(
                    _source_snapshot_sync,
                    state=state,
                    requested_ns=requested_ns,
                    config_store=self._vault_config_store,
                    max_notes=max_notes,
                    note_id=note_id,
                    max_entries=max_entries,
                    max_total_bytes=max_total_bytes,
                    max_file_bytes=max_file_bytes,
                    max_errors=max_errors,
                )
            )


def _source_snapshot_sync(
    state: _ScanState,
    requested_ns: int,
    config_store: ObsidianVaultConfigStore,
    max_notes: int,
    max_entries: int,
    max_total_bytes: int,
    max_file_bytes: int,
    max_errors: int,
    note_id: str | None = None,
) -> ObsidianVaultSourceSnapshot:
    """Discover and parse one bounded source snapshot in one worker."""
    started_ns = time.monotonic_ns()
    config = config_store.current()
    limits = (max_notes, max_entries, max_total_bytes, max_file_bytes, max_errors)
    empty = state.empty
    if (
        note_id is not None
        and empty is not None
        and requested_ns < empty.started_ns
        and config == empty.config
        and limits == empty.limits
        and all(identity != note_id for _, identity, _ in state.payloads.values())
    ):
        return empty.result
    state.empty = None
    vault_path = config.vault_path
    root = resolve_note_path(
        vault_path=vault_path, relative_path=config.alexandria_root
    )
    if not root.exists():
        return ObsidianVaultSourceSnapshot(
            notes=(),
            complete=False,
            scanned_paths=0,
            errors=("SOURCE_UNAVAILABLE",),
        )
    scan = scan_managed_markdown_paths(
        root=root,
        max_entries=max_entries,
        max_files=max_notes,
        max_errors=max_errors,
    )
    errors = list(scan.errors)
    bounded_paths = scan.paths
    notes: list[ObsidianNoteIndex] = []
    current: dict[tuple[Path, Path], _CachedSource] = {}
    total_bytes = 0
    validator = DiscoveredNotePathValidator(vault_path, config.alexandria_root)
    for discovered in bounded_paths:
        try:
            path, stat = validator.validate_with_stat(discovered)
            if (
                stat.st_size > max_file_bytes
                or total_bytes + stat.st_size > max_total_bytes
            ):
                _append_source_error(errors, "SOURCE_SCAN_LIMIT_EXCEEDED", max_errors)
                break
            total_bytes += stat.st_size
            key = (vault_path, path)
            signature = (stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
            cached = state.payloads.get(key)
            if cached is not None and cached[0] == signature:
                current[key] = cached
                if cached[1] is None or (note_id is not None and cached[1] != note_id):
                    continue
                if cached[2] is not None:
                    notes.append(pickle.loads(cached[2]))
                    continue
            payload = note_snapshot_payload_from_path(
                path=path,
                relative_path=str(path.relative_to(vault_path)),
                max_source_bytes=max(1, stat.st_size),
            )
            identity = payload.note_id if payload is not None else None
            selected = note_id is None or identity == note_id
            if time.time_ns() - stat.st_mtime_ns > _RACY_WRITE_MARGIN_NS:
                # Keep only the validated ID for an unrelated file.
                current[key] = (
                    signature,
                    identity,
                    pickle.dumps(payload) if selected and payload is not None else None,
                )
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
        if selected and payload is not None:
            notes.append(payload)
    state.payloads = current
    result = ObsidianVaultSourceSnapshot(
        notes=tuple(notes),
        complete=scan.complete and not errors,
        scanned_paths=len(bounded_paths),
        errors=tuple(errors),
        entries_seen=scan.entries_seen,
        total_bytes=total_bytes,
    )
    # Recently written files are not cached, so their IDs cannot prove absence.
    if (
        note_id is not None
        and result.complete
        and not notes
        and len(current) == result.scanned_paths
    ):
        state.empty = _EmptyScan(started_ns, config, limits, result)
    return result


def _source_validation_error_code(error: ObsidianValidationError) -> str:
    """Map path-validation failures to bounded, secret-free scan codes."""
    if "PATH_SECURITY_VIOLATION" in str(error):
        return "PATH_SECURITY_VIOLATION"
    return "SOURCE_VALIDATION_FAILED"


def _append_source_error(errors: list[str], error: str, max_errors: int) -> None:
    """Retain bounded source diagnostics without unbounded error growth."""
    if len(errors) < max_errors:
        errors.append(error)
