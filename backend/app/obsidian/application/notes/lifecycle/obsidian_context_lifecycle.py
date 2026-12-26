"""Canonical Context lifecycle mutations for Obsidian Markdown."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from app.obsidian.application.notes.obsidian_note_indexer import read_source_text
from app.obsidian.application.notes.writing.obsidian_note_persistence import (
    persist_existing_cas_and_index,
)
from app.obsidian.domain.contracts.obsidian_contracts import ObsidianNoteIndex
from app.obsidian.domain.entities.obsidian_note import ObsidianIndexError, ObsidianNote
from app.obsidian.domain.event_enum.obsidian_enums import (
    ObsidianIndexErrorCode,
)
from app.obsidian.domain.repositories.index import (
    ObsidianIndexRepositories,
)
from app.obsidian.infrastructure.markdown.frontmatter import (
    update_frontmatter_scalars,
)
from app.obsidian.infrastructure.markdown.paths import resolve_note_path
from app.shared.exceptions.obsidian_exceptions import (
    ObsidianIndexWriteError,
    ObsidianValidationError,
    ObsidianWriteConflictError,
)
from app.shared.infrastructure.critical_task import run_critical_sync
from app.shared.types.types_convert_utils import now_utc


class ObsidianContextLifecycleCoordinator:
    """Patch Context lifecycle scalars while preserving canonical YAML."""

    def __init__(
        self,
        repository: ObsidianIndexRepositories,
        vault_path: Path,
        alexandria_root: str,
    ) -> None:
        self._repository = repository
        self._vault_path = vault_path
        self._alexandria_root = alexandria_root

    async def mark_superseded(
        self,
        superseded_context_id: str,
        replacement_context_id: str,
    ) -> ObsidianNote:
        """Record one idempotent supersede backlink on canonical Markdown."""
        superseded = await self._repository.notes.get_by_id(superseded_context_id)
        if superseded is None:
            raise ObsidianValidationError(
                "INVALID_SUPERSEDE: superseded Context disappeared during save"
            )
        existing_replacement = superseded.frontmatter.get("superseded_by_context_id")
        if existing_replacement not in (None, replacement_context_id):
            raise ObsidianValidationError(
                "INVALID_SUPERSEDE: Context already has a different replacement"
            )
        if (
            existing_replacement == replacement_context_id
            and superseded.status == "superseded"
        ):
            return superseded
        version = superseded.frontmatter.get("version")
        next_version = version + 1 if isinstance(version, int) else 2
        return await self.update_scalars(
            superseded,
            {
                "status": "superseded",
                "version": str(next_version),
                "superseded_by_context_id": replacement_context_id,
            },
        )

    async def update_scalars(
        self,
        note: ObsidianNote,
        replacements: Mapping[str, str],
    ) -> ObsidianNote:
        """Patch owned scalars without rewriting unrelated YAML.

        Args:
            replacements: Owned top-level scalar values to update.
        """

        def persist() -> ObsidianNoteIndex | None:
            absolute = resolve_note_path(self._vault_path, note.relative_path)
            if not note.source_hash:
                raise ObsidianValidationError("INVALID_SUPERSEDE: missing source hash")
            updated_text = update_frontmatter_scalars(
                read_source_text(path=absolute, max_source_bytes=None),
                {**replacements, "updated_at": now_utc().isoformat()},
            )
            return persist_existing_cas_and_index(
                absolute=absolute,
                document=updated_text,
                safe_path=note.relative_path,
                alexandria_root=self._alexandria_root,
                expected_source_hash=note.source_hash,
            )

        try:
            payload = await run_critical_sync(persist)
        except ObsidianWriteConflictError as exc:
            raise ObsidianValidationError(
                "INVALID_SUPERSEDE: source changed, reindex before retry"
            ) from exc
        if payload is None:
            raise ObsidianValidationError("updated Context lost managed frontmatter")
        try:
            return await self._repository.writes.upsert_note(payload)
        except ObsidianIndexWriteError as exc:
            await self._repository.errors.record_index_error(
                ObsidianIndexError(
                    note_path=note.relative_path,
                    context_id=note.note_id,
                    error_code=ObsidianIndexErrorCode.INDEX_WRITE_FAILED,
                    error_message="Rebuildable index write failed",
                    detected_at=now_utc(),
                )
            )
            raise ObsidianValidationError(
                "INDEX_WRITE_FAILED: updated Markdown was preserved for reindex"
            ) from exc
