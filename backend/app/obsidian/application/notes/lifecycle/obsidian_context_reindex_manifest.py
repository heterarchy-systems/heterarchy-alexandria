"""Typed contracts for Context reindex manifest validation."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from app.obsidian.domain.contracts.obsidian_contracts import ObsidianNoteIndex
from app.obsidian.domain.event_enum.obsidian_enums import AlexandriaNoteType


@dataclass(frozen=True, slots=True, kw_only=True)
class ContextReindexCandidate:
    """One parsed managed note awaiting manifest validation and indexing."""

    path: Path
    payload: ObsidianNoteIndex


def supersedes_context_id(payload: ObsidianNoteIndex) -> str | None:
    """Return the forward supersede reference for a Context note."""
    if payload.alexandria_type is not AlexandriaNoteType.CONTEXT:
        return None
    value = payload.frontmatter.get("supersedes_context_id")
    return value if isinstance(value, str) else None
