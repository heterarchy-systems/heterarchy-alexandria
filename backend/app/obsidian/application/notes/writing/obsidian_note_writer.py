"""Serialize canonical-note writes and validate source compare-and-swap fences."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from functools import partial
from typing import Literal

import app.obsidian.application.notes.writing.obsidian_note_persistence as source_persistence
from app.obsidian.application.graph.diagnostics.obsidian_graph_link_renderer import (
    add_or_update_alexandria_links_section,
)
from app.obsidian.application.notes.frontmatter.obsidian_frontmatter_redaction import (
    redacted_frontmatter,
)
from app.obsidian.application.notes.frontmatter.obsidian_note_write_metadata import (
    apply_write_history,
    frontmatter_for_explicit_write,
    write_is_unchanged,
)
from app.obsidian.application.notes.lifecycle.obsidian_authoritative_read import (
    authoritative_note_from_path_async,
)
from app.obsidian.application.notes.lifecycle.obsidian_context_save_policy import (
    apply_context_save_policy,
)
from app.obsidian.application.notes.obsidian_note_indexer import (
    read_source_text,
)
from app.obsidian.application.notes.obsidian_note_templates import (
    default_note_path,
)
from app.obsidian.application.service.notes.obsidian_note_service_contracts import (
    ObsidianNoteSupersedeHook,
)
from app.obsidian.application.service.notes.obsidian_write_target_resolver import (
    ObsidianWriteTargetResolver,
)
from app.obsidian.application.vault.index_errors import (
    index_error_code,
)
from app.obsidian.domain.contracts.obsidian_contracts import (
    ObsidianSaveNote,
)
from app.obsidian.domain.entities.obsidian_note import (
    ObsidianIndexError,
    ObsidianNote,
)
from app.obsidian.domain.event_enum.obsidian_enums import (
    AlexandriaNoteType,
    ObsidianFrontmatterMode,
    ObsidianIndexErrorCode,
)
from app.obsidian.domain.repositories.index import (
    ObsidianIndexRepositories,
)
from app.obsidian.infrastructure.markdown.frontmatter import (
    render_markdown_document,
)
from app.obsidian.infrastructure.markdown.paths import (
    resolve_note_path,
    safe_relative_path,
)
from app.obsidian.infrastructure.obsidian_vault_config_store import (
    ObsidianVaultConfigStore,
)
from app.shared.compute.native_text_hashing import hash_text
from app.shared.exceptions.obsidian_exceptions import (
    ObsidianIndexWriteError,
    ObsidianNotFoundError,
    ObsidianStoredProjectionError,
    ObsidianValidationError,
    ObsidianWriteConflictError,
)
from app.shared.infrastructure.critical_task import run_critical_sync
from app.shared.infrastructure.identifiers import new_uuid
from app.shared.types.types_convert_utils import now_utc
from app.shared.utils.secret_redaction import redact_secret_text


@dataclass(frozen=True, slots=True)
class NoteWriteCommit:
    """Immutable internal result for one serialized source write."""

    note: ObsidianNote
    mutated: bool
    source_hash: str | None


class ObsidianNoteWriter:
    """Prepare, commit and reconcile one serialized canonical-note write."""

    def __init__(
        self,
        repository: ObsidianIndexRepositories,
        vault_config_store: ObsidianVaultConfigStore,
        write_target_resolver: ObsidianWriteTargetResolver,
        mark_context_superseded: ObsidianNoteSupersedeHook,
        record_index_error: Callable[[ObsidianIndexError], Awaitable[None]],
    ) -> None:
        """Create a writer with the existing index and source owners."""
        self._repository = repository
        self._vault_config_store = vault_config_store
        self._write_target_resolver = write_target_resolver
        self._mark_context_superseded = mark_context_superseded
        self._record_index_error = record_index_error

    async def save_note_serialized(
        self,
        payload: ObsidianSaveNote,
        existing_note: ObsidianNote | None,
        frontmatter_mode: ObsidianFrontmatterMode,
        require_cas_on_existing: bool,
    ) -> NoteWriteCommit:
        """Save one note while serializing canonical read-check-replace writes.

        Args:
            existing_note: Resolved existing note when executing an explicit update/upsert.
            require_cas_on_existing: Fail closed when overwriting an existing note without CAS.

        Returns:
            Immutable committed note, mutation state and raw source hash.
            ``source_hash`` is ``None`` when no new bytes were written.
        """
        config = self._vault_config_store.current()
        title = payload.title.strip()
        if not title:
            raise ObsidianValidationError("title is required")
        redaction = redact_secret_text(payload.body)
        if redaction.blocked:
            raise ObsidianValidationError("high-risk secret content cannot be saved")
        frontmatter_payload, frontmatter_warnings = redacted_frontmatter(
            payload.frontmatter
        )
        payload = replace(payload, frontmatter=frontmatter_payload)
        relative_path = payload.relative_path or default_note_path(
            root=config.alexandria_root,
            note_type=payload.alexandria_type,
            title=title,
        )
        safe_path = str(safe_relative_path(relative_path))
        absolute = resolve_note_path(
            vault_path=config.vault_path, relative_path=safe_path
        )
        indexed_note = await self._repository.notes.get_by_path(safe_path)
        self._write_target_resolver._validate_expected_content_hash(
            payload=payload,
            indexed_note=indexed_note,
            safe_path=safe_path,
            require_cas_on_existing=require_cas_on_existing,
        )
        await source_persistence.validate_expected_source_state(
            payload=payload,
            indexed_note=indexed_note,
            safe_path=safe_path,
            vault_path=config.vault_path,
            alexandria_root=config.alexandria_root,
        )
        if (
            payload.note_id is not None
            and indexed_note is not None
            and indexed_note.note_id != payload.note_id
        ):
            raise ObsidianValidationError(
                f"Obsidian path is already indexed with a different id: {safe_path}"
            )
        note_id = (
            payload.note_id
            or (None if indexed_note is None else indexed_note.note_id)
            or self._write_target_resolver.note_id_from_existing_file(absolute)
            or new_uuid()
        )
        id_match = await self._repository.notes.get_by_id(note_id)
        if id_match is not None and id_match.relative_path != safe_path:
            raise ObsidianValidationError(
                f"DUPLICATE_CONTEXT_ID: {note_id} is already used by "
                f"{id_match.relative_path}"
            )
        warnings = [*redaction.warnings, *frontmatter_warnings]
        frontmatter = frontmatter_for_explicit_write(
            payload,
            note_id=note_id,
            title=title,
            existing=existing_note,
            mode=frontmatter_mode,
            redaction_warnings=warnings,
        )
        body = add_or_update_alexandria_links_section(
            body=redaction.redacted_content,
            frontmatter=frontmatter,
        )
        if existing_note is not None and write_is_unchanged(
            existing=existing_note,
            desired_frontmatter=frontmatter,
            desired_body=body,
        ):
            return NoteWriteCommit(note=existing_note, mutated=False, source_hash=None)
        frontmatter = apply_write_history(
            frontmatter,
            existing=existing_note,
            body=body,
        )
        supersedes_context_id: str | None = None
        if payload.alexandria_type is AlexandriaNoteType.CONTEXT:
            policy = await apply_context_save_policy(
                payload=payload,
                note_id=note_id,
                frontmatter=frontmatter,
                body=body,
                repository=self._repository.notes,
            )
            if policy.duplicate is not None:
                return NoteWriteCommit(
                    note=policy.duplicate, mutated=False, source_hash=None
                )
            frontmatter = policy.frontmatter
            supersedes_context_id = policy.supersedes_context_id
        document = render_markdown_document(frontmatter=frontmatter, body=body)
        if absolute.exists():
            expected_raw_hash = indexed_note.source_hash if indexed_note else None
            if expected_raw_hash is None:
                try:
                    expected_raw_hash = hash_text(
                        await run_critical_sync(
                            partial(
                                read_source_text,
                                path=absolute,
                                max_source_bytes=None,
                            )
                        )
                    )
                except (OSError, UnicodeError) as exc:
                    raise ObsidianWriteConflictError(
                        "OBSIDIAN_WRITE_CONFLICT: existing Markdown cannot be "
                        f"hashed before replacement: {safe_path}",
                        current_content_hash=None,
                    ) from exc
            index_payload = await run_critical_sync(
                partial(
                    source_persistence.persist_existing_cas_and_index,
                    absolute=absolute,
                    document=document,
                    safe_path=safe_path,
                    alexandria_root=config.alexandria_root,
                    expected_source_hash=expected_raw_hash,
                ),
            )
        else:
            index_payload = await run_critical_sync(
                partial(
                    source_persistence.persist_new_and_index,
                    absolute=absolute,
                    document=document,
                    safe_path=safe_path,
                    alexandria_root=config.alexandria_root,
                ),
            )
        if index_payload is None:
            raise ObsidianValidationError(
                "saved note is missing Alexandria frontmatter"
            )
        try:
            note = await self._repository.writes.upsert_note(index_payload)
        except ObsidianIndexWriteError as exc:
            raise await self._stored_source_error(
                exc,
                relative_path=safe_path,
                note_id=note_id,
                indexed=None,
                error_code=ObsidianIndexErrorCode.INDEX_WRITE_FAILED,
                failed_stage="metadata_index",
                unreadable_message=(
                    "INDEX_WRITE_FAILED: canonical Markdown was preserved for reindex"
                ),
            ) from exc
        if (
            payload.alexandria_type is AlexandriaNoteType.CONTEXT
            and supersedes_context_id is not None
        ):
            try:
                await self._mark_context_superseded(
                    superseded_context_id=supersedes_context_id,
                    replacement_context_id=note.note_id,
                )
            except (OSError, ObsidianValidationError) as exc:
                raise await self._stored_source_error(
                    exc,
                    relative_path=safe_path,
                    note_id=note.note_id,
                    indexed=note,
                    error_code=index_error_code(exc),
                    failed_stage="context_supersession",
                    unreadable_message=(
                        "INDEX_WRITE_FAILED: replacement Markdown was preserved for "
                        "reindex reconciliation"
                    ),
                ) from exc
        return NoteWriteCommit(
            note=note, mutated=True, source_hash=index_payload.source_hash
        )

    async def _stored_source_error(
        self,
        error: Exception,
        relative_path: str,
        note_id: str,
        indexed: ObsidianNote | None,
        error_code: ObsidianIndexErrorCode,
        failed_stage: Literal["metadata_index", "context_supersession"],
        unreadable_message: str,
    ) -> ObsidianStoredProjectionError | ObsidianValidationError:
        """Record a failure after the Markdown commit and report the stored source."""
        config = self._vault_config_store.current()
        try:
            stored = await authoritative_note_from_path_async(
                vault_path=config.vault_path,
                relative_path=relative_path,
                alexandria_root=config.alexandria_root,
                expected_note_id=note_id,
                indexed=indexed,
                index_error=None,
            )
        except (
            OSError,
            ValueError,
            ObsidianNotFoundError,
            ObsidianValidationError,
        ):
            stored = None
        await self._record_index_error(
            ObsidianIndexError(
                note_path=relative_path,
                context_id=note_id,
                error_code=error_code,
                error_message=str(error),
                detected_at=now_utc(),
            )
        )
        if stored is None:
            return ObsidianValidationError(unreadable_message)
        return ObsidianStoredProjectionError(note=stored, failed_stage=failed_stage)
