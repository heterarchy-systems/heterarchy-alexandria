"""Repair raw and parsed Obsidian note frontmatter."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from functools import partial
from pathlib import Path

import anyio
import anyio.to_thread

import app.obsidian.application.notes.writing.obsidian_note_persistence as source_persistence
from app.obsidian.application.notes.obsidian_note_indexer import read_source_text
from app.obsidian.domain.contracts.obsidian_contracts import ObsidianNoteIndex
from app.obsidian.domain.entities.obsidian_note import (
    ObsidianFrontmatterRepairResult,
    ObsidianIndexError,
    ObsidianNote,
)
from app.obsidian.domain.event_enum.obsidian_enums import (
    ObsidianIndexErrorCode,
)
from app.obsidian.domain.event_enum.obsidian_note_write_enums import (
    RedactionPlaceholder,
    ServerOwnedFrontmatterField,
)
from app.obsidian.domain.repositories.index import (
    IObsidianIndexWriteRepository,
)
from app.obsidian.infrastructure.markdown.frontmatter import (
    parse_markdown_document,
    render_frontmatter_block,
    split_frontmatter_region,
)
from app.obsidian.infrastructure.markdown.paths import (
    resolve_note_path,
    safe_relative_path,
)
from app.obsidian.infrastructure.obsidian_vault_config_store import (
    ObsidianVaultConfigStore,
)
from app.shared.application.index_maintenance_coordinator import (
    IndexMaintenanceCoordinator,
)
from app.shared.compute.native_text_hashing import hash_text
from app.shared.exceptions.obsidian_exceptions import (
    ObsidianIndexWriteError,
    ObsidianNotFoundError,
    ObsidianValidationError,
    ObsidianWriteConflictError,
)
from app.shared.infrastructure.critical_task import run_critical_sync
from app.shared.types.extra_types import JSONObject
from app.shared.types.types_convert_utils import now_utc
from app.shared.utils.secret_redaction import redact_secret_text

_SERVER_OWNED_FRONTMATTER_FIELDS = frozenset(ServerOwnedFrontmatterField)


def reject_redaction_placeholders(content: str) -> None:
    """Reject masked placeholders in canonical write payloads.

    Raises:
        ObsidianValidationError: A placeholder would overwrite exact source data.
    """
    for placeholder in RedactionPlaceholder:
        if placeholder.value in content:
            raise ObsidianValidationError(
                "REPAIR_CONTENT_PLACEHOLDER: canonical write payloads cannot "
                f"contain the redaction placeholder {placeholder.value}"
            )


@dataclass(frozen=True, slots=True)
class _RepairSource:
    """Hash-fenced source bytes of the note under repair."""

    absolute: Path
    safe_path: str
    alexandria_root: str
    text: str
    content_hash: str


class ObsidianNoteRepair:
    """Own raw and frontmatter note repair behind the existing mutation lane."""

    def __init__(
        self,
        repository: IObsidianIndexWriteRepository,
        vault_config_store: ObsidianVaultConfigStore,
        index_maintenance_coordinator: IndexMaintenanceCoordinator,
        record_index_error: Callable[[ObsidianIndexError], Awaitable[None]],
        on_chunks_mutated: Callable[[], Awaitable[None]],
    ) -> None:
        """Bind the repair operations to the shared source and write lane.

        Args:
            index_maintenance_coordinator: Existing source mutation lock owner.
            record_index_error: Best-effort owner for reindex diagnostics.
            on_chunks_mutated: Required hook invoked after chunk mutations.
        """
        self._repository = repository
        self._vault_config_store = vault_config_store
        self._index_maintenance_coordinator = index_maintenance_coordinator
        self._record_index_error = record_index_error
        self._on_chunks_mutated = on_chunks_mutated

    async def repair_note_raw(
        self,
        *,
        path: str,
        expected_content_hash: str,
        raw_content: str,
    ) -> ObsidianNote:
        """Replace one note's raw source after CAS and parse validation.

        This is the bounded write side of the raw-repair workflow: the
        caller reads the raw source, fixes the frontmatter or body, and
        submits the full replacement text. The replacement is accepted
        only when the byte-hash CAS matches, the content is secret-free,
        and the repaired source parses cleanly — so a malformed note can
        be recovered in place without a quarantine detour.

        Args:
            path: Vault-relative Markdown path of the note to repair.
        """
        async with self._index_maintenance_coordinator.write_operation(
            "obsidian_raw_repair"
        ):
            source = await self._source_for_repair(path, expected_content_hash)
            reject_redaction_placeholders(raw_content)
            redaction = redact_secret_text(raw_content)
            if redaction.blocked:
                raise ObsidianValidationError(
                    "high-risk secret content cannot be saved"
                )
            if redaction.redaction_count > 0:
                # Masking a canonical write payload would persist placeholders in
                # place of the caller's exact bytes; repair must fail closed.
                raise ObsidianValidationError(
                    "REPAIR_CONTENT_REDACTED: replacement source contains "
                    "secret-like values; submit the exact source bytes instead"
                )
            try:
                parse_markdown_document(raw_content)
            except ValueError as exc:
                raise ObsidianValidationError(
                    f"REPAIR_CONTENT_INVALID: repaired source must parse: {exc}"
                ) from exc
            index_payload = await self._persist_or_restore(
                source, raw_content, "REPAIR_CONTENT_INVALID"
            )
            note = await self._index(index_payload)
        await self._on_chunks_mutated()
        return note

    async def repair_note_frontmatter(
        self,
        *,
        path: str,
        expected_content_hash: str,
        replacement_frontmatter: JSONObject,
    ) -> ObsidianFrontmatterRepairResult:
        """Replace one note's frontmatter while preserving exact body bytes.

        This is the byte-preserving repair for stale or malformed frontmatter:
        the durable body bytes are spliced in front of the replacement
        frontmatter block without re-serializing the body, server-owned fields
        are refused in caller input, and redaction placeholders are refused.

        Args:
            path: Vault-relative Markdown path of the note to repair.

        Returns:
            Before/after hash evidence with body preservation proof.

        Raises:
            ObsidianWriteConflictError: When the CAS hash does not match.
            ObsidianValidationError: When the repair cannot preserve the body
                or the replacement is not acceptable canonical frontmatter.
        """
        async with self._index_maintenance_coordinator.write_operation(
            "obsidian_frontmatter_repair"
        ):
            source = await self._source_for_repair(path, expected_content_hash)
            current_text = source.text
            _, body_before = split_frontmatter_region(current_text)
            body_hash_before = hash_text(body_before)
            forbidden = sorted(
                field
                for field in replacement_frontmatter
                if field in _SERVER_OWNED_FRONTMATTER_FIELDS
            )
            if forbidden:
                raise ObsidianValidationError(
                    "REPAIR_FRONTMATTER_SERVER_OWNED: forbidden fields: "
                    + ", ".join(forbidden)
                )
            try:
                previous_frontmatter = parse_markdown_document(current_text).frontmatter
            except ValueError:
                removed = []
            else:
                removed = sorted(
                    set(previous_frontmatter) & _SERVER_OWNED_FRONTMATTER_FIELDS
                )
            rendered_block = render_frontmatter_block(replacement_frontmatter)
            reject_redaction_placeholders(rendered_block)
            redaction = redact_secret_text(rendered_block)
            if redaction.blocked or redaction.redaction_count > 0:
                raise ObsidianValidationError(
                    "REPAIR_FRONTMATTER_REDACTED: replacement frontmatter contains "
                    "secret-like values; repair must fail closed"
                )
            repaired_text = rendered_block + body_before
            index_payload = await self._persist_or_restore(
                source,
                repaired_text,
                "REPAIR_FRONTMATTER_INVALID: repaired source must parse",
            )
            verified_text = await _read_repair_text(source.absolute)
            _, body_after = split_frontmatter_region(verified_text)
            note = await self._index(index_payload)
            result = ObsidianFrontmatterRepairResult(
                content_hash_before=expected_content_hash,
                content_hash_after=hash_text(verified_text),
                body_hash_before=body_hash_before,
                body_hash_after=hash_text(body_after),
                body_byte_exact_preserved=body_after == body_before,
                removed_server_owned_fields=tuple(removed),
                parse_status="OK",
                index_status=note.index_status.value,
                note_id=note.note_id,
                relative_path=note.relative_path,
            )
        await self._on_chunks_mutated()
        return result

    async def _source_for_repair(
        self, path: str, expected_content_hash: str
    ) -> _RepairSource:
        """Read the durable source and fence it with the caller's raw hash."""
        config = self._vault_config_store.current()
        safe_path = str(safe_relative_path(path))
        absolute = resolve_note_path(
            vault_path=config.vault_path, relative_path=safe_path
        )
        if not absolute.exists():
            raise ObsidianNotFoundError(f"Obsidian note not found: {safe_path}")
        text = await _read_repair_text(absolute)
        current_hash = hash_text(text)
        if current_hash != expected_content_hash:
            raise ObsidianWriteConflictError(
                "OBSIDIAN_WRITE_CONFLICT: expected content hash does not match "
                f"the current note: {safe_path}",
                current_content_hash=current_hash,
            )
        return _RepairSource(
            absolute=absolute,
            safe_path=safe_path,
            alexandria_root=config.alexandria_root,
            text=text,
            content_hash=current_hash,
        )

    async def _persist_or_restore(
        self, source: _RepairSource, repaired_text: str, invalid_message: str
    ) -> ObsidianNoteIndex:
        """Replace the source, restoring it when the result is not a managed note."""
        restore = partial(
            source_persistence.restore_source_if_owned,
            absolute=source.absolute,
            expected_document=repaired_text,
            previous_document=source.text,
        )
        try:
            index_payload = await run_critical_sync(
                partial(
                    source_persistence.persist_existing_cas_and_index,
                    source.absolute,
                    repaired_text,
                    source.safe_path,
                    source.alexandria_root,
                    expected_source_hash=source.content_hash,
                ),
            )
        except ValueError as exc:
            await run_critical_sync(restore)
            raise ObsidianValidationError(f"{invalid_message}: {exc}") from exc
        if index_payload is None:
            await run_critical_sync(restore)
            raise ObsidianValidationError(
                "repaired note is missing Alexandria frontmatter"
            )
        return index_payload

    async def _index(self, index_payload: ObsidianNoteIndex) -> ObsidianNote:
        """Index the repaired source, recording a reindex hint on failure."""
        try:
            return await self._repository.upsert_note(index_payload)
        except ObsidianIndexWriteError as exc:
            await self._record_index_error(
                ObsidianIndexError(
                    note_path=index_payload.relative_path,
                    context_id=index_payload.note_id,
                    error_code=ObsidianIndexErrorCode.INDEX_WRITE_FAILED,
                    error_message=str(exc),
                    detected_at=now_utc(),
                )
            )
            raise ObsidianValidationError(
                "INDEX_WRITE_FAILED: canonical Markdown was preserved for reindex"
            ) from exc


async def _read_repair_text(path: Path) -> str:
    """Read raw source text off the event loop."""
    try:
        return await anyio.to_thread.run_sync(
            partial(read_source_text, path=path, max_source_bytes=None),
            limiter=anyio.to_thread.current_default_thread_limiter(),
        )
    except (OSError, UnicodeError) as exc:
        raise ObsidianValidationError("SOURCE_READ_FAILED") from exc
