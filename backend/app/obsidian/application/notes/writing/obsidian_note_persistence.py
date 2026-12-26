"""One owner for atomic Markdown persistence and index-error evidence."""

from __future__ import annotations

import logging
from functools import partial
from pathlib import Path
from typing import TypedDict

import anyio
import anyio.to_thread

from app.obsidian.application.notes.lifecycle.obsidian_authoritative_read import (
    authoritative_note_from_path_async,
    source_matches_hash,
)
from app.obsidian.application.notes.obsidian_note_indexer import (
    note_index_from_path,
    read_source_text,
)
from app.obsidian.domain.contracts.obsidian_contracts import ObsidianSaveNote
from app.obsidian.domain.entities.obsidian_note import (
    ObsidianIndexError,
    ObsidianNote,
    ObsidianNoteIndex,
)
from app.obsidian.domain.event_enum.obsidian_enums import (
    ObsidianIndexStatus,
)
from app.obsidian.domain.repositories.index import (
    IObsidianIndexErrorRepository,
)
from app.obsidian.infrastructure.markdown.atomic_markdown_write import (
    atomic_write_markdown,
)
from app.shared.compute.native_text_hashing import hash_text
from app.shared.exceptions.obsidian_exceptions import (
    ObsidianNotFoundError,
    ObsidianValidationError,
    ObsidianWriteConflictError,
)

logger = logging.getLogger(__name__)


class IndexErrorLogExtra(TypedDict):
    """Safe, bounded fields attached to an index-error log entry."""

    note_path: str
    index_error_code: str


def persist_new_and_index(
    absolute: Path,
    document: str,
    safe_path: str,
    alexandria_root: str,
) -> ObsidianNoteIndex | None:
    """Persist a brand-new note and parse its native index payload in one worker.

    Args:
        safe_path: Validated Vault-relative path.

    Returns:
        Parsed index payload, or None for unmanaged Markdown.
    """
    if absolute.exists():
        raise ObsidianWriteConflictError(
            f"OBSIDIAN_WRITE_CONFLICT: note already exists before create write: {safe_path}",
            current_content_hash=None,
        )
    atomic_write_markdown(path=absolute, content=document)
    return note_index_from_path(
        path=absolute,
        relative_path=safe_path,
        alexandria_root=alexandria_root,
    )


def persist_existing_cas_and_index(
    absolute: Path,
    document: str,
    safe_path: str,
    alexandria_root: str,
    *,
    expected_source_hash: str,
) -> ObsidianNoteIndex | None:
    """Persist an existing note behind raw-source SHA-256 CAS and re-index it.

    Args:
        safe_path: Validated Vault-relative path.
        expected_source_hash: Required raw-source SHA-256 hash prior to replacement.

    Returns:
        Parsed index payload, or None for unmanaged Markdown.

    Raises:
        ObsidianWriteConflictError: The source no longer matches the CAS value.
    """
    try:
        current_text = read_source_text(path=absolute, max_source_bytes=None)
    except (OSError, UnicodeError) as exc:
        raise ObsidianWriteConflictError(
            f"OBSIDIAN_WRITE_CONFLICT: source cannot be verified before persistence: {safe_path}",
            current_content_hash=None,
        ) from exc
    current_hash = hash_text(current_text)
    if current_hash != expected_source_hash:
        raise ObsidianWriteConflictError(
            "OBSIDIAN_WRITE_CONFLICT: source changed before persistence",
            current_content_hash=current_hash,
        )
    atomic_write_markdown(path=absolute, content=document)
    return note_index_from_path(
        path=absolute,
        relative_path=safe_path,
        alexandria_root=alexandria_root,
    )


async def record_index_error_best_effort(
    index_error: ObsidianIndexError,
    repository: IObsidianIndexErrorRepository,
) -> None:
    """Persist diagnostics without replacing the canonical write failure.

    Returns:
        None. Repository errors remain best-effort, as on the original service.
    """
    try:
        await repository.record_index_error(index_error)
    except Exception:
        logger.exception(
            "failed to persist Obsidian index error",
            extra=IndexErrorLogExtra(
                note_path=index_error.note_path,
                index_error_code=index_error.error_code.value,
            ),
        )


async def validate_expected_source_state(
    payload: ObsidianSaveNote,
    indexed_note: ObsidianNote | None,
    safe_path: str,
    vault_path: Path,
    alexandria_root: str,
) -> None:
    """Reject CAS writes when Markdown drifted from the PostgreSQL projection.

    When the indexed raw-source hash still matches, the caller may proceed. A
    mismatch is resolved through the authoritative Markdown parser because
    Context ``content_hash`` covers its logical body rather than raw source.

    Args:
        safe_path: Validated Vault-relative Markdown path.

    Raises:
        ObsidianWriteConflictError: The canonical source cannot be proven current.
    """
    if payload.expected_content_hash is None:
        return
    if indexed_note is None:
        absolute = vault_path / safe_path
        try:
            current_text = await anyio.to_thread.run_sync(
                func=partial(read_source_text, path=absolute, max_source_bytes=None),
                limiter=anyio.to_thread.current_default_thread_limiter(),
            )
        except (OSError, UnicodeError) as exc:
            raise ObsidianWriteConflictError(
                "OBSIDIAN_WRITE_CONFLICT: unindexed Markdown cannot be verified "
                f"before compare-and-swap: {safe_path}",
                current_content_hash=None,
            ) from exc
        current_hash = hash_text(current_text)
        if current_hash != payload.expected_content_hash:
            raise ObsidianWriteConflictError(
                "OBSIDIAN_WRITE_CONFLICT: expected content hash does not match "
                f"unindexed source on disk: {safe_path}",
                current_content_hash=current_hash,
            )
        return
    if indexed_note.source_hash is not None and await anyio.to_thread.run_sync(
        func=partial(
            source_matches_hash,
            vault_path=vault_path,
            relative_path=safe_path,
            alexandria_root=alexandria_root,
            source_hash=indexed_note.source_hash,
            max_source_bytes=indexed_note.size_bytes,
        ),
        limiter=anyio.to_thread.current_default_thread_limiter(),
    ):
        return
    try:
        current = await authoritative_note_from_path_async(
            vault_path=vault_path,
            relative_path=safe_path,
            alexandria_root=alexandria_root,
            indexed=indexed_note,
            expected_note_id=indexed_note.note_id,
            index_error=None,
        )
    except (OSError, ValueError, ObsidianNotFoundError, ObsidianValidationError) as exc:
        raise ObsidianWriteConflictError(
            "OBSIDIAN_WRITE_CONFLICT: canonical Markdown cannot be verified "
            f"before compare-and-swap: {safe_path}",
            current_content_hash=None,
        ) from exc
    if current.index_status is ObsidianIndexStatus.STALE:
        raise ObsidianWriteConflictError(
            "OBSIDIAN_WRITE_CONFLICT: canonical Markdown changed since the "
            f"indexed compare-and-swap token was observed: {safe_path}",
            current_content_hash=None,
        )


def restore_source_if_owned(
    absolute: Path,
    expected_document: str,
    previous_document: str,
) -> None:
    """Restore a failed repair only when its candidate still owns the current bytes.

    Args:
        previous_document: Original source captured before the repair.

    Raises:
        ObsidianWriteConflictError: Source changed or cannot be verified for rollback.
    """
    try:
        current = read_source_text(absolute, max_source_bytes=None)
    except (OSError, UnicodeError) as exc:
        raise ObsidianWriteConflictError(
            "OBSIDIAN_WRITE_CONFLICT: source cannot be verified before repair rollback",
            current_content_hash=None,
        ) from exc
    if current == previous_document:
        return
    if current != expected_document:
        raise ObsidianWriteConflictError(
            "OBSIDIAN_WRITE_CONFLICT: source changed before repair rollback",
            current_content_hash=hash_text(current),
        )
    atomic_write_markdown(path=absolute, content=previous_document)
