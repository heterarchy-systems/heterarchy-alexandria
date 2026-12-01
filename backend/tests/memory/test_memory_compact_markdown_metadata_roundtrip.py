"""Memory Compact Markdown persistence contracts."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from app.memory.domain.entities.memory_compact import (
    MemoryCompact,
    MemoryCompactSourceRef,
)
from app.memory.domain.event_enum.memory_compact_enums import (
    MemoryCompactReviewVerdict,
    MemoryCompactStatus,
)
from app.memory.infrastructure.repositories.memory_compacts.obsidian_markdown_parser import (
    read_compact_file,
)
from app.memory.infrastructure.repositories.memory_compacts.obsidian_markdown_serializer import (
    serialize_compact,
)

_JUNE = datetime(2026, 6, 1, tzinfo=UTC)
_JULY = datetime(2026, 7, 1, 12, 30, 15, 123456, tzinfo=UTC)


def test_serialized_compact_reads_back_as_the_same_entity(tmp_path: Path) -> None:
    """Every persisted field survives write and read, including YAML-hostile text."""
    compact = MemoryCompact(
        id="compact-1",
        project="it's: [true] # 123",
        covered_from=_JUNE,
        covered_to=_JULY,
        markdown_body="# Title\n\nLine two three\vfour\ffive",
        status=MemoryCompactStatus.CURRENT,
        source_refs=(
            MemoryCompactSourceRef(
                id="ref-1",
                compact_id="compact-1",
                source_type="obsidian",
                source_id="source-1",
                title="Quote ' and \" [x]\u2028line\u2029para\x85nel",
                detail_path="Contexts/Source One.md",
                source_hash="abc",
            ),
            MemoryCompactSourceRef(
                id="ref-2",
                compact_id="compact-1",
                source_type="memory_compact",
                source_id="source-2",
                title="Second",
                detail_path="id:source-2",
                source_hash=None,
            ),
        ),
        created_at=_JUNE,
        updated_at=_JULY,
        archived_at=None,
        review_verdict=MemoryCompactReviewVerdict.PASS,
        review_score=18,
        review_max_score=20,
        reviewed_at=_JULY,
        reviewed_body_hash="0123",
        review_receipt_hash="true",
        source_set_hash="1e10",
        compaction_policy_version="memory-compact-v2",
        generation_revision=3,
        generated_at=_JULY,
    )
    path = tmp_path / "compact.md"
    path.write_text(serialize_compact(compact), encoding="utf-8")

    assert read_compact_file(path) == compact


def test_stored_vault_compact_format_restores_source_refs(tmp_path: Path) -> None:
    """Compacts already stored in the vault keep reading with structured refs."""
    note_path = tmp_path / "stored-compact.md"
    note_path.write_text(
        f"""---
alexandria_type: 'memory_compact'
id: 'legacy-compact'
status: 'CURRENT'
project: 'heterarchy-alexandria'
created_at: '2026-08-01T00:00:00Z'
updated_at: '2026-08-01T00:00:00Z'
covered_from: '2026-07-01T00:00:00Z'
covered_to: '2026-07-31T00:00:00Z'
review_score: '17'
source_refs: [{{"id":"ref-1","compact_id":"legacy-compact","source_type":"obsidian","source_id":"source-1","title":"Source One","detail_path":"Contexts/Source One.md","source_hash":null}},{{"id":"ref-2","source_type":"memory_compact","source_id":"source-2","title":"Source Two","detail_path":"id:source-2","source_hash":null}}]
---
# Stored Compact
""",
        encoding="utf-8",
    )

    compact = read_compact_file(note_path)

    assert compact is not None
    assert compact.review_score == 17
    assert compact.markdown_body == "# Stored Compact"
    assert [(ref.id, ref.compact_id, ref.source_id) for ref in compact.source_refs] == [
        ("ref-1", "legacy-compact", "source-1"),
        ("ref-2", "legacy-compact", "source-2"),
    ]


def test_read_compact_file_returns_none_on_invalid_utf8(tmp_path: Path) -> None:
    """Corrupt non-UTF-8 files should return None instead of raising UnicodeDecodeError."""
    note_path = tmp_path / "corrupt-utf8.md"
    note_path.write_bytes(b"---\nalexandria_type: memory_compact\n---\n\xff\xfe\xfd")

    assert read_compact_file(note_path) is None


def test_read_compact_file_marks_whitespace_or_boolean_updated_at_missing(
    tmp_path: Path,
) -> None:
    """Blank or non-string updated_at values should set updated_at_missing to True."""
    note_path = tmp_path / "blank-updated-at.md"
    note_path.write_text(
        """---
alexandria_type: memory_compact
id: blank-updated-at
status: CURRENT
project: heterarchy-alexandria
created_at: '2026-08-01T00:00:00Z'
updated_at: '   '
covered_from: '2026-07-01T00:00:00Z'
covered_to: '2026-07-31T00:00:00Z'
---
# Blank Updated At
""",
        encoding="utf-8",
    )

    compact = read_compact_file(note_path)

    assert compact is not None
    assert compact.metadata_warnings == ("memory_compact_timestamp_missing",)
