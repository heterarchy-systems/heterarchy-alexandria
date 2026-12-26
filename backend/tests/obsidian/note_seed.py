"""Write test notes through the production upsert path."""

from __future__ import annotations

from dataclasses import replace

from app.obsidian.application.notes.obsidian_note_templates import default_note_path
from app.obsidian.application.service.notes.obsidian_note_service import (
    ObsidianNoteService,
)
from app.obsidian.domain.contracts.obsidian_contracts import (
    ObsidianSaveNote,
    ObsidianWriteNote,
)
from app.obsidian.domain.entities.obsidian_note import ObsidianNote
from app.obsidian.domain.event_enum.obsidian_enums import (
    ObsidianFrontmatterMode,
    ObsidianWriteMatchBy,
    ObsidianWriteMode,
)


async def save_note(
    notes: ObsidianNoteService, payload: ObsidianSaveNote
) -> ObsidianNote:
    """Upsert by id when the payload has one, otherwise by its path."""
    match_by = ObsidianWriteMatchBy.NOTE_ID
    if payload.note_id is None:
        match_by = ObsidianWriteMatchBy.PATH
        if payload.relative_path is None:
            payload = replace(
                payload,
                relative_path=default_note_path(
                    root="Alexandria",
                    note_type=payload.alexandria_type,
                    title=payload.title,
                ),
            )
    result = await notes.write_note(
        ObsidianWriteNote(
            note=payload,
            write_mode=ObsidianWriteMode.UPSERT,
            match_by=match_by,
            frontmatter_mode=ObsidianFrontmatterMode.REPLACE_USER_FIELDS,
            provided_fields=None,
        )
    )
    return result.note
