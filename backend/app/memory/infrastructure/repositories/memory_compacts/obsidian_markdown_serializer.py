"""Canonical Markdown serializer for Obsidian-backed Memory Compacts."""

from __future__ import annotations

from datetime import datetime

from app.memory.domain.entities.memory_compact import MemoryCompact
from app.memory.infrastructure.repositories.memory_compacts.obsidian_markdown_contracts import (
    ALEXANDRIA_MEMORY_COMPACT_TYPE,
    DEFAULT_MEMORY_COMPACT_SOURCE,
    DEFAULT_MEMORY_COMPACT_TAGS,
)
from app.obsidian.infrastructure.markdown.frontmatter import (
    render_frontmatter_block,
    timestamp_text,
)
from app.shared.serialization.orjson_codec import dumps_json
from app.shared.types.extra_types import JSONObject, JSONValue
from app.shared.types.types_convert_utils import aware_utc_datetime


def serialize_compact(compact: MemoryCompact) -> str:
    """Serialize one Memory Compact entity into an Obsidian Markdown note.

    Args:
        compact: Memory Compact entity to write.

    Returns:
        Markdown note text with YAML frontmatter followed directly by the body.
    """
    source_refs: list[JSONValue] = [
        {
            "id": source_ref.id,
            "compact_id": source_ref.compact_id,
            "source_type": source_ref.source_type,
            "source_id": source_ref.source_id,
            "title": source_ref.title,
            "detail_path": source_ref.detail_path,
            "source_hash": source_ref.source_hash,
        }
        for source_ref in compact.source_refs
    ]
    frontmatter: JSONObject = {
        "alexandria_type": ALEXANDRIA_MEMORY_COMPACT_TYPE,
        "id": compact.id,
        "tags": list(DEFAULT_MEMORY_COMPACT_TAGS),
        "status": compact.status.value,
        "source": DEFAULT_MEMORY_COMPACT_SOURCE,
        "project": compact.project,
        "covered_from": _timestamp(compact.covered_from),
        "covered_to": _timestamp(compact.covered_to),
        "created_at": _timestamp(compact.created_at),
        "updated_at": _timestamp(compact.updated_at),
        "archived_at": _timestamp(compact.archived_at),
        "review_verdict": compact.review_verdict.value
        if compact.review_verdict is not None
        else None,
        "reviewed_body_hash": compact.reviewed_body_hash,
        "review_receipt_hash": compact.review_receipt_hash,
        "review_score": _decimal(compact.review_score),
        "review_max_score": _decimal(compact.review_max_score),
        "reviewed_at": _timestamp(compact.reviewed_at),
        "source_set_hash": compact.source_set_hash,
        "compaction_policy_version": compact.compaction_policy_version,
        "generation_revision": _decimal(compact.generation_revision),
        "generated_at": _timestamp(compact.generated_at),
        "source_refs": dumps_json(source_refs).decode("utf-8"),
        "source_ref_links": [
            link
            for source_ref in compact.source_refs
            if (link := _obsidian_source_link(source_ref.detail_path)) is not None
        ],
    }
    body = compact.markdown_body.rstrip("\n")
    return f"{render_frontmatter_block(frontmatter)}{body}\n"


def _timestamp(value: datetime | None) -> str | None:
    """Render an optional timestamp as UTC ISO-8601 text with a ``Z`` suffix."""
    return None if value is None else timestamp_text(aware_utc_datetime(value))


def _decimal(value: int | None) -> str | None:
    """Render an optional integer as decimal text, matching stored compacts."""
    return None if value is None else str(value)


def _obsidian_source_link(detail_path: str) -> str | None:
    """Return an Obsidian wikilink when ``detail_path`` names a vault note."""
    normalized = detail_path.strip().lstrip("/")
    if not normalized.lower().endswith(".md") or "://" in normalized:
        return None
    return f"[[{normalized[:-3]}]]"
