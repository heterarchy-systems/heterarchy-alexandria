"""Mapping helpers for Obsidian index ORM rows."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

import anyio
from pydantic import TypeAdapter

from app.obsidian.domain.entities.obsidian_note import (
    ObsidianNote,
)
from app.obsidian.domain.event_enum.obsidian_enums import (
    AlexandriaNoteType,
    ObsidianIndexStatus,
)
from app.obsidian.infrastructure.models.obsidian_index_models import (
    ObsidianContextRevisionORM,
    ObsidianFileORM,
)

CONTEXT_REVISION = TypeAdapter(ObsidianNote)


def note_from_model(model: ObsidianFileORM, include_body: bool = True) -> ObsidianNote:
    """Map a persisted note model to an Obsidian note."""
    return ObsidianNote(
        note_id=model.note_id,
        relative_path=model.relative_path,
        alexandria_type=AlexandriaNoteType(model.alexandria_type),
        title=model.title,
        status=model.status,
        tags=tuple(model.tags),
        project=model.project,
        source=model.source,
        content_hash=model.content_hash,
        frontmatter=model.frontmatter_json,
        body=model.body if include_body else "",
        index_status=ObsidianIndexStatus(model.index_status),
        error_message=model.error_message,
        size_bytes=model.size_bytes,
        modified_at=model.modified_at,
        indexed_at=model.indexed_at,
        revision_seen_at=model.revision_seen_at,
        source_hash=model.source_hash,
    )


async def displaced_revision(
    prior: ObsidianNote, replaced_at: datetime
) -> ObsidianContextRevisionORM | None:
    """Preserve eligible prior evidence before a write or an error replaces its index row."""
    if (
        prior.indexed_at is None
        or not prior.retains_history()
        or not prior.is_shared_source(prior.project)
    ):
        return None
    seen_at = prior.revision_seen_at or max(prior.indexed_at, prior.modified_at)
    if seen_at >= replaced_at:
        return None
    snapshot = await anyio.to_thread.run_sync(CONTEXT_REVISION.dump_json, prior)
    return ObsidianContextRevisionORM(
        note_id=prior.note_id,
        seen_at=seen_at,
        replaced_at=replaced_at,
        snapshot=snapshot.decode("utf-8"),
    )


def matches_tags(tags: Sequence[str], required: Sequence[str]) -> bool:
    """Return whether note tags satisfy the requested filters.

    Returns:
        True when the requested filters match; otherwise False.
    """
    if not required:
        return True
    tag_set = set(tags)
    return all(tag in tag_set for tag in required)


def obsidian_excerpt(text: str, limit: int = 240) -> str:
    """Build a bounded Obsidian note excerpt."""
    normalized = " ".join(text.split())
    if len(normalized) <= limit:
        return normalized
    return f"{normalized[: limit - 1]}…"
