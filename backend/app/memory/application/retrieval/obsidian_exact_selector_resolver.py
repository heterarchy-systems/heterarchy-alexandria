"""Canonical Obsidian source adapter for exact high-level recall selectors."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime

import anyio

from app.memory.application.integration.obsidian_context_read_mapper import (
    context_record_from_obsidian_note,
)
from app.memory.domain.contracts.recall_contracts import (
    RecallExactSelector,
    RecallExactSelectorResolver,
    RecallLogicalIdentitySelector,
    RecallNoteIdSelector,
    RecallPathSelector,
)
from app.memory.domain.entities.context_read_models import (
    ContextChunkRecord,
    ContextSearchMatch,
)
from app.memory.domain.types.context_payload_types import ContextMetadataPayload
from app.obsidian.application.notes.lifecycle.obsidian_canonical_note_path import (
    canonical_managed_note_path,
)
from app.obsidian.application.service.notes.obsidian_canonical_identity_service import (
    ObsidianCanonicalIdentityService,
)
from app.obsidian.application.service.obsidian_service_ports import (
    ObsidianReadinessPort,
    ObsidianReadPort,
)
from app.obsidian.domain.entities.obsidian_note import ObsidianNote
from app.obsidian.domain.event_enum.obsidian_enums import (
    ObsidianIdentityResolution,
    ObsidianIndexStatus,
)
from app.shared.compute.native_text_hashing import hash_text
from app.shared.exceptions.memory_context_exceptions import MemoryContextValidationError
from app.shared.exceptions.obsidian_exceptions import (
    ObsidianNotFoundError,
    ObsidianValidationError,
)
from app.shared.search.markdown_text_chunking import split_markdown_text
from app.shared.utils.text_metrics import count_word_tokens


class ObsidianExactSelectorResolver(RecallExactSelectorResolver):
    """Read exact canonical Markdown through Obsidian's source-owned facade."""

    def __init__(
        self,
        reader: ObsidianReadPort,
        vault: ObsidianReadinessPort,
        canonical_identity_service: ObsidianCanonicalIdentityService,
        revision_at: Callable[[ObsidianNote, datetime], Awaitable[ObsidianNote | None]]
        | None = None,
    ) -> None:
        self._reader = reader
        self._vault = vault
        self._canonical_identity_service = canonical_identity_service
        self._revision_at = revision_at

    async def resolve(
        self,
        selector: RecallExactSelector,
        known_at: datetime | None = None,
    ) -> tuple[ContextSearchMatch, ...]:
        """Read one exact note and map it into the existing Context read model.

        Returns:
            Single-element match tuple when found, or empty tuple when absent.

        Raises:
            MemoryContextValidationError: If selector validation fails.
        """
        try:
            note = await self._read_selector(selector, historical=known_at is not None)
        except ObsidianNotFoundError:
            return ()
        except ObsidianValidationError as exc:
            raise MemoryContextValidationError(str(exc)) from exc
        if note is None:
            return ()
        if known_at is not None and self._revision_at is not None:
            prior = await self._revision_at(note, known_at)
            if prior is None:
                return ()
            if prior is not note:
                if (
                    isinstance(selector, RecallPathSelector)
                    and prior.relative_path != note.relative_path
                ):
                    return ()
                if isinstance(
                    selector, RecallLogicalIdentitySelector
                ) and not self._canonical_identity_service.matches_edition(
                    prior, selector.logical_identity
                ):
                    return ()
                return (await anyio.to_thread.run_sync(retained_source_match, prior),)
        return (await anyio.to_thread.run_sync(source_match_from_note, note),)

    async def _read_selector(
        self, selector: RecallExactSelector, historical: bool
    ) -> ObsidianNote | None:
        """Resolve selector precedence through canonical source owners.

        Returns:
            Resolved ObsidianNote if found, otherwise None.

        Raises:
            MemoryContextValidationError: If no selector field is set or logical
                identity resolution is ambiguous.
        """
        if isinstance(selector, RecallNoteIdSelector):
            return await self._reader.read_note(
                note_id=selector.note_id.strip().removeprefix("obsidian:")
            )
        if isinstance(selector, RecallPathSelector):
            canonical_path = canonical_managed_note_path(
                path=selector.path.strip(),
                alexandria_root=self._vault.vault_location().alexandria_root,
            )
            return await self._reader.read_note_by_path(relative_path=canonical_path)
        resolved = await self._canonical_identity_service.resolve_logical_identity(
            selector.logical_identity, active_only=not historical
        )
        if resolved.resolution == ObsidianIdentityResolution.AMBIGUOUS:
            raise MemoryContextValidationError(
                "AMBIGUOUS_CANONICAL_IDENTITY: exact logical identity has multiple matches"
            )
        if resolved.existing_note_id is None:
            return None
        return await self._reader.read_note(note_id=resolved.existing_note_id)


def retained_source_match(note: ObsidianNote) -> ContextSearchMatch:
    """A historical edition must never masquerade as the current live reference."""
    match = source_match_from_note(note)
    match.context.context_metadata["authority"] = "HISTORICAL"
    match.context.restore_prompt = None
    match.why_retrieved = "Retained source edition witnessed before the cutoff."
    return match


def source_match_from_note(note: ObsidianNote) -> ContextSearchMatch:
    """Build a source-backed match using the canonical chunking and hashing authority."""
    context = context_record_from_obsidian_note(note)
    chunks = split_markdown_text(title=note.title, content=note.body)
    if chunks:
        source_chunk = chunks[0]
        chunk = ContextChunkRecord(
            id=f"{context.id}:source:{source_chunk.chunk_index}",
            context_id=context.id,
            chunk_index=source_chunk.chunk_index,
            heading=source_chunk.heading,
            content=source_chunk.content,
            token_count=count_word_tokens(source_chunk.content),
            content_hash=hash_text(source_chunk.content),
            chunk_metadata=ContextMetadataPayload(
                title=note.title,
                heading=source_chunk.heading or note.title,
            ),
            created_at=context.updated_at,
        )
    else:
        chunk = ContextChunkRecord(
            id=f"{context.id}:source:0",
            context_id=context.id,
            chunk_index=0,
            heading=note.title,
            content=note.body,
            token_count=0,
            content_hash=note.content_hash,
            chunk_metadata={},
            created_at=context.updated_at,
        )
    why = "Exact canonical source selector read"
    if note.index_status is ObsidianIndexStatus.UNINDEXED:
        why += "; retrieval projection is UNINDEXED"
    elif note.index_status is ObsidianIndexStatus.STALE:
        why += "; retrieval projection is STALE"
    return ContextSearchMatch(
        context=context,
        chunk=chunk,
        score=1.0,
        fts_score=None,
        vector_score=None,
        why_retrieved=why,
        graph_score=None,
    )
