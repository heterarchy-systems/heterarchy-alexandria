"""Read-only project memory review over a bounded, source-verified index page."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime

from app.memory.application.integration.obsidian_context_read_mapper import (
    context_record_from_obsidian_note,
)
from app.memory.application.retrieval.temporal.memory_temporal_recall_policy import (
    state_is_current,
)
from app.memory.application.retrieval.temporal.memory_temporal_recall_service import (
    temporal_state_from_context_metadata,
)
from app.memory.domain.event_enum.context_enums import (
    MemoryFunction,
    MemoryReviewReason,
)
from app.obsidian.application.notes.reading.obsidian_note_reader import (
    ObsidianNoteReader,
)
from app.obsidian.domain.entities.obsidian_note import ObsidianNote
from app.shared.exceptions.memory_context_exceptions import MemoryContextValidationError
from app.shared.types.types_convert_utils import now_utc


@dataclass(frozen=True, slots=True, kw_only=True)
class ReviewPage:
    """The page and the representative of each duplicate family, read together."""

    members: tuple[tuple[str, str], ...]
    notes: tuple[ObsidianNote, ...]
    next_after: str | None


@dataclass(frozen=True, slots=True, kw_only=True)
class MemoryFinding:
    """One operator action item with no note content."""

    note_id: str
    reasons: tuple[MemoryReviewReason, ...]
    duplicate_of: str | None


def _lifecycle(note: ObsidianNote, now: datetime) -> MemoryReviewReason | None:
    context = context_record_from_obsidian_note(note, verify_body_hash=False)
    state = temporal_state_from_context_metadata(context=context, now=now)
    if note.status.casefold() == "superseded" or (state and state.superseded_by):
        return MemoryReviewReason.SUPERSEDED
    if state and state.valid_to is not None and state.valid_to <= now:
        return MemoryReviewReason.EXPIRED
    if not state_is_current(state=state, context=context, now=now):
        return MemoryReviewReason.NOT_YET_CURRENT
    return None


class ProjectMemoryReview:
    """Inspect shared project notes without writing or interpreting their text."""

    def __init__(
        self,
        reader: ObsidianNoteReader,
        read_page: Callable[[str, str | None, int], Awaitable[ReviewPage]],
    ) -> None:
        self._reader = reader
        self._read_page = read_page

    async def inspect(
        self, project: str, after: str | None, limit: int
    ) -> tuple[int, str | None, tuple[MemoryFinding, ...]]:
        """Verify the indexed page before releasing any identifiers or counts."""
        page = await self._read_page(project, after, limit)
        notes = await self._reader.verify_sources(page.notes)
        required = {key for pair in page.members for key in pair}
        if notes.keys() != required or any(
            not n.has_shared_owner(project) for n in notes.values()
        ):
            raise MemoryContextValidationError(
                "Project source unavailable or changed. Refresh the index before review."
            )
        now = now_utc()
        states = {key: _lifecycle(note=n, now=now) for key, n in notes.items()}
        findings: list[MemoryFinding] = []
        for key, first in page.members:
            reasons: list[MemoryReviewReason] = []
            duplicate = None
            if (reason := states[key]) is not None:
                reasons.append(reason)
            elif key != first and states[first] is None:
                reasons.append(MemoryReviewReason.DUPLICATE)
                duplicate = first
            if (
                notes[key].frontmatter.get("memory_function")
                == MemoryFunction.PROCEDURAL
            ):
                reasons.append(MemoryReviewReason.PROCEDURE_REVIEW)
            if reasons:
                findings.append(
                    MemoryFinding(
                        note_id=key, duplicate_of=duplicate, reasons=tuple(reasons)
                    )
                )
        return len(page.members), page.next_after, tuple(findings)
