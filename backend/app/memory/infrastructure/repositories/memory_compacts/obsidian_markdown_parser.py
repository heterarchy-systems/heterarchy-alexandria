"""Memory Compact entity mapping for Obsidian Markdown notes.

Frontmatter parsing belongs to the Rust document-analysis authority behind
``parse_markdown_document``. The body is taken byte-exact after the closing
delimiter because review fences hash it; the shared parser normalizes line
separators the way ``str.splitlines`` does.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from pathlib import Path

from app.memory.domain.entities.memory_compact import (
    MemoryCompact,
    MemoryCompactSourceRef,
)
from app.memory.domain.event_enum.memory_compact_enums import (
    MemoryCompactReviewVerdict,
    MemoryCompactStatus,
    MemoryStewardReadinessWarningCode,
)
from app.memory.infrastructure.repositories.memory_compacts.obsidian_markdown_contracts import (
    ALEXANDRIA_MEMORY_COMPACT_TYPE,
)
from app.obsidian.infrastructure.markdown.frontmatter import (
    FrontmatterValue,
    frontmatter_text,
    parse_markdown_document,
    split_frontmatter_region,
)
from app.shared.infrastructure.identifiers import new_uuid
from app.shared.serialization.orjson_codec import loads_json
from app.shared.types.extra_types import JSONValue
from app.shared.types.types_convert_utils import aware_utc_datetime

type CompactFrontmatter = Mapping[str, FrontmatterValue]


def read_compact_file(path: Path) -> MemoryCompact | None:
    """Read one Obsidian note when it is a valid Alexandria Memory Compact.

    Args:
        path: Markdown note path.

    Returns:
        Memory Compact entity, or None for unreadable, non-compact, or invalid
        notes.
    """
    try:
        text = path.read_text(encoding="utf-8")
        frontmatter = parse_markdown_document(text).frontmatter
        _, body = split_frontmatter_region(text)
    except OSError, UnicodeDecodeError, ValueError:
        return None
    if frontmatter.get("alexandria_type") != ALEXANDRIA_MEMORY_COMPACT_TYPE:
        return None
    try:
        return _CompactFrontmatterMapper.compact(frontmatter, body)
    except KeyError, TypeError, ValueError:
        return None


class _CompactFrontmatterMapper:
    """Map parsed Memory Compact frontmatter values to the domain entity."""

    @staticmethod
    def compact(frontmatter: CompactFrontmatter, body: str) -> MemoryCompact:
        """Build the entity; missing or malformed required fields raise."""
        mapper = _CompactFrontmatterMapper
        compact_id = mapper.required_text(frontmatter, "id")
        created_at = mapper.timestamp(frontmatter, "created_at", None)
        updated_text = frontmatter_text(frontmatter, "updated_at")
        updated_at_missing = not (updated_text and updated_text.strip())
        updated_at = mapper.timestamp(frontmatter, "updated_at", created_at)
        review_verdict = frontmatter_text(frontmatter, "review_verdict")
        return MemoryCompact(
            id=compact_id,
            project=frontmatter_text(frontmatter, "project"),
            covered_from=mapper.timestamp(frontmatter, "covered_from", created_at),
            covered_to=mapper.timestamp(frontmatter, "covered_to", updated_at),
            markdown_body=body.rstrip("\n"),
            status=MemoryCompactStatus(
                mapper.required_text(frontmatter, "status").strip().upper()
            ),
            source_refs=mapper.source_refs(
                frontmatter.get("source_refs"), compact_id=compact_id
            ),
            created_at=created_at,
            updated_at=updated_at,
            archived_at=mapper.optional_timestamp(frontmatter, "archived_at"),
            review_verdict=MemoryCompactReviewVerdict(review_verdict)
            if review_verdict
            else None,
            reviewed_body_hash=frontmatter_text(frontmatter, "reviewed_body_hash"),
            review_receipt_hash=frontmatter_text(frontmatter, "review_receipt_hash"),
            review_score=mapper.optional_int(frontmatter, "review_score"),
            review_max_score=mapper.optional_int(frontmatter, "review_max_score"),
            reviewed_at=mapper.optional_timestamp(frontmatter, "reviewed_at"),
            source_set_hash=frontmatter_text(frontmatter, "source_set_hash"),
            compaction_policy_version=frontmatter_text(
                frontmatter, "compaction_policy_version"
            ),
            generation_revision=mapper.optional_int(frontmatter, "generation_revision"),
            generated_at=mapper.optional_timestamp(frontmatter, "generated_at"),
            metadata_warnings=(
                (
                    MemoryStewardReadinessWarningCode.MEMORY_COMPACT_TIMESTAMP_MISSING.value,
                )
                if updated_at_missing
                else ()
            ),
        )

    @staticmethod
    def required_text(frontmatter: CompactFrontmatter, key: str) -> str:
        """Read a required non-empty text value."""
        value = frontmatter[key]
        if not isinstance(value, str) or not value:
            raise ValueError(f"Missing Memory Compact frontmatter: {key}")
        return value

    @staticmethod
    def timestamp(
        frontmatter: CompactFrontmatter, key: str, fallback: datetime | None
    ) -> datetime:
        """Read a populated timestamp, else ``fallback``; raise when neither exists."""
        value = frontmatter_text(frontmatter, key)
        if value and value.strip():
            return _parse_timestamp(value)
        if fallback is None:
            raise ValueError(f"Missing Memory Compact frontmatter: {key}")
        return fallback

    @staticmethod
    def optional_timestamp(
        frontmatter: CompactFrontmatter, key: str
    ) -> datetime | None:
        """Read an optional timestamp value."""
        value = frontmatter_text(frontmatter, key)
        return _parse_timestamp(value) if value else None

    @staticmethod
    def optional_int(frontmatter: CompactFrontmatter, key: str) -> int | None:
        """Read an optional integer stored as YAML integer or decimal text."""
        value = frontmatter.get(key)
        if isinstance(value, int) and not isinstance(value, bool):
            return value
        if isinstance(value, str) and value:
            return int(value)
        return None

    @staticmethod
    def source_refs(
        value: FrontmatterValue, compact_id: str
    ) -> tuple[MemoryCompactSourceRef, ...]:
        """Decode a JSON-array string or a sequence of JSON-object strings."""
        if isinstance(value, str):
            return _decode_source_refs(value, compact_id)
        if not isinstance(value, tuple):
            return ()
        return tuple(
            ref
            for item in value
            if isinstance(item, str) and item.strip()
            for ref in _decode_source_refs(
                item if item.strip().startswith("[") else f"[{item}]", compact_id
            )
        )


def _decode_source_refs(
    value: str, compact_id: str
) -> tuple[MemoryCompactSourceRef, ...]:
    """Decode one JSON array of source reference objects; invalid JSON is empty."""
    if not value:
        return ()
    try:
        decoded = loads_json(value)
    except ValueError:
        return ()
    if not isinstance(decoded, list):
        return ()
    return tuple(
        MemoryCompactSourceRef(
            id=str(item.get("id") or new_uuid()),
            compact_id=str(item.get("compact_id") or compact_id),
            source_type=str(item.get("source_type") or ""),
            source_id=str(item.get("source_id") or ""),
            title=str(item.get("title") or ""),
            detail_path=str(item.get("detail_path") or ""),
            source_hash=_optional_text(item.get("source_hash")),
        )
        for item in decoded
        if isinstance(item, dict)
    )


def _optional_text(value: JSONValue | None) -> str | None:
    """Return stripped non-blank text, otherwise None."""
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _parse_timestamp(value: str) -> datetime:
    """Parse ISO-8601 text (``Z`` suffix accepted) as an aware UTC datetime."""
    return aware_utc_datetime(datetime.fromisoformat(value.replace("Z", "+00:00")))
