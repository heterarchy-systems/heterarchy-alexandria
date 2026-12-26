"""Unit contracts for Obsidian-to-Context read mapping."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

import app.memory.application.integration.obsidian_context_read_mapper as read_mapper_mod
from app.memory.application.integration.obsidian_context_read_mapper import (
    context_record_from_obsidian_note,
)
from app.memory.domain.event_enum.context_enums import ContextScope
from app.memory.infrastructure.repositories.contexts.obsidian.obsidian_context_mapping import (
    context_record_from_obsidian_row,
)
from app.obsidian.application.notes.frontmatter.obsidian_context_frontmatter_mapper import (
    context_content_hash,
)
from app.obsidian.domain.entities.obsidian_note import ObsidianNote
from app.obsidian.domain.event_enum.obsidian_enums import (
    AlexandriaNoteType,
    ObsidianIndexStatus,
)
from app.obsidian.infrastructure.models.obsidian_index_models import ObsidianFileORM


def test_non_context_note_derives_context_projection_content_hash() -> None:
    """A foreign note hash must not override generalized Context integrity."""
    body = "# Runtime Seal\n\nVerified."
    indexed_at = datetime(2026, 8, 23, tzinfo=UTC)
    note = ObsidianNote(
        note_id="impl_runtime_seal",
        relative_path="Alexandria/History/Runtime Seal.md",
        alexandria_type=AlexandriaNoteType.IMPLEMENTATION_HISTORY,
        title="Runtime Seal",
        status="active",
        tags=(),
        project="heterarchy-alexandria",
        source=None,
        content_hash="f" * 64,
        frontmatter={"content_hash": "0" * 64},
        body=body,
        index_status=ObsidianIndexStatus.INDEXED,
        error_message=None,
        size_bytes=len(body.encode("utf-8")),
        modified_at=indexed_at,
        indexed_at=indexed_at,
        source_hash=None,
    )

    mapped = context_record_from_obsidian_note(note)

    assert mapped.context_metadata["content_hash"] == context_content_hash(body)


@pytest.mark.parametrize(
    (
        "alexandria_type",
        "source_status",
        "project",
        "source_scope",
        "expected_scope",
    ),
    [
        (
            AlexandriaNoteType.IMPLEMENTATION_HISTORY,
            "completed",
            "heterarchy-alexandria",
            "not-a-context-scope",
            ContextScope.PROJECT,
        ),
        (
            AlexandriaNoteType.JOB_PLAN,
            "planned",
            "heterarchy-alexandria",
            "PROJECT",
            ContextScope.PROJECT,
        ),
        (
            AlexandriaNoteType.PROMPT,
            "inactive",
            "Evidence Intelligence",
            "GLOBAL",
            ContextScope.GLOBAL,
        ),
        (
            AlexandriaNoteType.PROMPT,
            "inactive",
            "Evidence Intelligence",
            "SYSTEM",
            ContextScope.PROJECT,
        ),
        (AlexandriaNoteType.SKILL, "SAVED", None, "GLOBAL", ContextScope.GLOBAL),
    ],
)
def test_non_context_note_uses_generalized_projection_identity(
    alexandria_type: AlexandriaNoteType,
    source_status: str,
    project: str | None,
    source_scope: str,
    expected_scope: ContextScope,
) -> None:
    """Foreign note lifecycle and scope fields must not become Context invariants."""
    body = "# Generalized Projection\n\nRecallable source note."
    indexed_at = datetime(2026, 8, 24, tzinfo=UTC)
    note = ObsidianNote(
        note_id=f"projection_{alexandria_type.value}",
        relative_path=f"Alexandria/Projection/{alexandria_type.value}.md",
        alexandria_type=alexandria_type,
        title="Generalized Projection",
        status=source_status,
        tags=(),
        project=project,
        source="projection-test",
        content_hash="f" * 64,
        frontmatter={
            "status": source_status,
            "scope": source_scope,
            "content_hash": "0" * 64,
            "context_kind": "NOT_A_CONTEXT_KIND",
        },
        body=body,
        index_status=ObsidianIndexStatus.INDEXED,
        error_message=None,
        size_bytes=len(body.encode("utf-8")),
        modified_at=indexed_at,
        indexed_at=indexed_at,
        source_hash=None,
    )

    mapped = context_record_from_obsidian_note(note)

    assert mapped.scope is expected_scope
    assert mapped.visibility is expected_scope
    assert mapped.context_metadata["lifecycle_status"] == "active"
    assert mapped.context_metadata["source_status"] == source_status
    assert mapped.context_metadata["content_hash"] == context_content_hash(body)


def test_context_note_keeps_fail_closed_content_hash_validation() -> None:
    """Canonical Context notes must still reject a mismatched integrity hash."""
    body = "# Canonical Context\n\nVerified."
    indexed_at = datetime(2026, 8, 23, tzinfo=UTC)
    note = ObsidianNote(
        note_id="ctx_integrity",
        relative_path="Alexandria/Contexts/Integrity.md",
        alexandria_type=AlexandriaNoteType.CONTEXT,
        title="Canonical Context",
        status="active",
        tags=(),
        project="heterarchy-alexandria",
        source=None,
        content_hash="f" * 64,
        frontmatter={
            "scope": "GLOBAL",
            "content_hash": "0" * 64,
        },
        body=body,
        index_status=ObsidianIndexStatus.INDEXED,
        error_message=None,
        size_bytes=len(body.encode("utf-8")),
        modified_at=indexed_at,
        indexed_at=indexed_at,
        source_hash=None,
    )

    try:
        context_record_from_obsidian_note(note)
    except ValueError as exc:
        assert str(exc).startswith("INVALID_CONTENT_HASH:")
    else:
        raise AssertionError("Context hash mismatch must fail closed")


def test_unindexed_archived_source_does_not_invent_archive_timestamp() -> None:
    """Archive time requires explicit lifecycle metadata on source-only reads."""
    body = "# Archived source\n\nHistorical source."
    modified_at = datetime(2026, 8, 23, tzinfo=UTC)
    note = ObsidianNote(
        note_id="ctx_archived_source",
        relative_path="Alexandria/Contexts/Archived Source.md",
        alexandria_type=AlexandriaNoteType.CONTEXT,
        title="Archived source",
        status="archived",
        tags=(),
        project=None,
        source=None,
        content_hash=context_content_hash(body),
        frontmatter={
            "scope": "GLOBAL",
            "status": "archived",
            "content_hash": context_content_hash(body),
        },
        body=body,
        index_status=ObsidianIndexStatus.UNINDEXED,
        error_message=None,
        size_bytes=len(body.encode("utf-8")),
        modified_at=modified_at,
        indexed_at=None,
        source_hash=None,
    )

    mapped = context_record_from_obsidian_note(note)

    assert mapped.archived_at is None
    assert mapped.updated_at == modified_at


def test_context_read_projection_preserves_canonical_temporal_metadata() -> None:
    """Canonical temporal frontmatter must survive into retrieval-readable metadata."""
    recorded_at = datetime(2026, 8, 25, 2, 0, tzinfo=UTC)
    observed_at = datetime(2026, 8, 24, 18, 0, tzinfo=UTC)
    valid_from = datetime(2026, 8, 24, 20, 0, tzinfo=UTC)
    valid_to = datetime(2026, 9, 1, 0, 0, tzinfo=UTC)
    body = "# Current state\n\nThe current durable state is active."
    content_hash = context_content_hash(body)
    note = ObsidianNote(
        note_id="temporal-projection-context",
        relative_path="Contexts/Temporal Projection Context.md",
        alexandria_type=AlexandriaNoteType.CONTEXT,
        title="Temporal Projection Context",
        status="active",
        tags=("temporal",),
        project="heterarchy-alexandria",
        source="test",
        content_hash=content_hash,
        frontmatter={
            "scope": "PROJECT",
            "project": "heterarchy-alexandria",
            "visibility": "PROJECT",
            "status": "active",
            "content_hash": content_hash,
            "version": 1,
            "context_kind": "MEMORY",
            "created_at": observed_at.isoformat(),
            "updated_at": recorded_at.isoformat(),
            "recorded_at": recorded_at.isoformat(),
            "observed_at": observed_at.isoformat(),
            "valid_from": valid_from.isoformat(),
            "valid_to": valid_to.isoformat(),
        },
        body=body,
        index_status=ObsidianIndexStatus.INDEXED,
        error_message=None,
        size_bytes=len(body.encode("utf-8")),
        modified_at=recorded_at,
        indexed_at=recorded_at,
        source_hash=None,
    )

    context = context_record_from_obsidian_note(note)

    assert context.context_metadata["recorded_at"] == recorded_at.isoformat()
    assert context.context_metadata["observed_at"] == observed_at.isoformat()
    assert context.context_metadata["valid_from"] == valid_from.isoformat()
    assert context.context_metadata["valid_to"] == valid_to.isoformat()


def test_metadata_only_projection_skips_ffi_rehash_and_uses_fallback_summary(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Metadata-only search rows must not invoke FFI hashing or keep full body."""
    indexed_at = datetime(2026, 8, 26, tzinfo=UTC)
    persisted_hash = "c" * 64

    def forbid_ffi_hash(_body: str) -> str:
        raise AssertionError("context_content_hash FFI must not be called")

    monkeypatch.setattr(read_mapper_mod, "context_content_hash", forbid_ffi_hash)

    context_row = ObsidianFileORM(
        note_id="ctx_fast_search",
        relative_path="Contexts/Fast Search.md",
        alexandria_type=AlexandriaNoteType.CONTEXT.value,
        title="Fast Search Context",
        status="active",
        tags=["perf"],
        project="heterarchy-alexandria",
        source="test",
        content_hash=persisted_hash,
        source_hash="d" * 64,
        frontmatter_json={
            "scope": "PROJECT",
            "project": "heterarchy-alexandria",
            "status": "active",
            "content_hash": persisted_hash,
        },
        body="MUST_NOT_BE_LOADED",
        index_status=ObsidianIndexStatus.INDEXED.value,
        error_message=None,
        size_bytes=128,
        modified_at=indexed_at,
        indexed_at=indexed_at,
    )

    mapped = context_record_from_obsidian_row(
        context_row,
        fallback_summary="   Chunk   fallback   excerpt   for   search   hit.   ",
    )
    assert mapped.content == ""
    assert mapped.summary == "Chunk fallback excerpt for search hit."
    assert mapped.context_metadata["content_hash"] == persisted_hash

    non_context_note = ObsidianNote(
        note_id="plan_fast_search",
        relative_path="Plans/Fast Plan.md",
        alexandria_type=AlexandriaNoteType.JOB_PLAN,
        title="Fast Plan",
        status="active",
        tags=(),
        project="heterarchy-alexandria",
        source=None,
        content_hash="e" * 64,
        frontmatter={"summary": "  Explicit frontmatter summary.  "},
        body="",
        index_status=ObsidianIndexStatus.INDEXED,
        error_message=None,
        size_bytes=64,
        modified_at=indexed_at,
        indexed_at=indexed_at,
        source_hash=None,
    )
    mapped_plan = context_record_from_obsidian_note(
        non_context_note,
        verify_body_hash=False,
        fallback_summary="Ignored chunk fallback",
    )
    assert mapped_plan.content == ""
    assert mapped_plan.summary == "Explicit frontmatter summary."
    assert mapped_plan.context_metadata["content_hash"] == "e" * 64

    mismatched_context_note = ObsidianNote(
        note_id="ctx_mismatch_no_ffi",
        relative_path="Contexts/Mismatch.md",
        alexandria_type=AlexandriaNoteType.CONTEXT,
        title="Mismatch Context",
        status="active",
        tags=(),
        project="heterarchy-alexandria",
        source=None,
        content_hash="a" * 64,
        frontmatter={
            "scope": "GLOBAL",
            "content_hash": "b" * 64,
        },
        body="",
        index_status=ObsidianIndexStatus.INDEXED,
        error_message=None,
        size_bytes=32,
        modified_at=indexed_at,
        indexed_at=indexed_at,
        source_hash=None,
    )
    with pytest.raises(ValueError, match=r"^INVALID_CONTENT_HASH:"):
        context_record_from_obsidian_note(
            mismatched_context_note,
            verify_body_hash=False,
        )
