"""Contract tests for recall metadata and bounded Context Packs."""

from __future__ import annotations

from tests.memory.noop_collaborators import make_context_match

from app.memory.application.retrieval.context_brief import build_context_brief
from app.memory.application.retrieval.context_pack import (
    select_pack_matches,
)
from app.memory.domain.types.context_payload_types import (
    MAX_CONTEXTS_PER_BRIEF,
    ContextMetadataPayload,
)
from app.memory.interface.schemas.context.context_brief_schema import (
    ContextBriefResponse,
)
from app.memory.interface.schemas.context.context_mapping import (
    context_payload,
    match_payload,
)
from app.memory.interface.schemas.context.context_search_schema import (
    ContextSearchMatchResponse,
)


def test_pack_selection_deduplicates_drops_superseded_and_caps_entries() -> None:
    duplicate = make_context_match(
        "ctx-0", score=0.1, content="lower duplicate", chunk_index=2
    )
    superseded = make_context_match(
        "ctx-old",
        score=1.0,
        metadata=ContextMetadataPayload(lifecycle_status="superseded"),
    )
    ranked = [
        make_context_match(f"ctx-{index}", score=float(20 - index))
        for index in range(12)
    ]

    selected = select_pack_matches([ranked[0], duplicate, superseded, *ranked[1:]])

    assert [match.context.id for match in selected] == [
        f"ctx-{index}" for index in range(MAX_CONTEXTS_PER_BRIEF)
    ]
    assert selected[0].chunk.content != "lower duplicate"


_BRIEF_CORE_CONTENT = (
    "# Handoff\n"
    "\n"
    "## Goal\n"
    "Ship the budgeted context brief.\n"
    "\n"
    "## Constraints\n"
    "Stay inside the delivery byte budget.\n"
    "\n"
    "## Unconfirmed Status\n"
    "Cache eviction behavior is unverified.\n"
    "\n"
    "## Next Actions\n"
    "Land the contract tests.\n"
    "\n"
    "## Summary\n"
    "Supplementary narrative that may be trimmed under budget pressure."
)


def test_context_brief_respects_byte_budget_preserves_core_and_reports_omissions() -> (
    None
):
    matches = [
        make_context_match("ctx-core", score=0.9, content=_BRIEF_CORE_CONTENT),
        make_context_match(
            "ctx-overflow",
            score=0.5,
            content=_BRIEF_CORE_CONTENT,
            chunk_index=2,
            metadata=ContextMetadataPayload(
                provenance={
                    "artifact_refs": ["artifact://test-results.json"],
                    "evidence_refs": [],
                }
            ),
        ),
    ]

    payload = build_context_brief(
        query="brief recall",
        matches=matches,
        byte_budget=2_000,
        record_budget=1,
    )
    response = ContextBriefResponse.model_validate(payload)

    assert len(payload["context_brief"].encode("utf-8")) == payload["total_bytes"]
    assert payload["total_bytes"] <= 2_000
    brief = payload["context_brief"]
    assert "Ship the budgeted context brief." in brief
    assert "Stay inside the delivery byte budget." in brief
    assert "Cache eviction behavior is unverified." in brief
    assert "Land the contract tests." in brief
    assert [entry["context_id"] for entry in payload["entries"]] == ["ctx-core"]
    assert response.entries[0].delivery_status == "new"
    overflow_omissions = [
        record
        for record in payload["omitted"]
        if record["context_id"] == "ctx-overflow"
    ]
    assert len(overflow_omissions) == 1
    assert overflow_omissions[0]["reason"] == "record_budget"
    refetch = overflow_omissions[0]["refetch"]
    assert refetch["query"] == "brief recall"
    assert refetch["context_id"] == "ctx-overflow"
    assert refetch["canonical_context_id"] == "ctx-overflow"
    assert refetch["chunk_id"] == "chunk-ctx-overflow-2"
    assert "artifact://test-results.json" in refetch["evidence_refs"]
    assert response.omitted[0].refetch.retrieval_strategy == "FTS_ONLY"


def test_context_brief_suppresses_unchanged_entries_and_flags_changed_delivery() -> (
    None
):
    unchanged = make_context_match(
        "ctx-same", score=0.9, content="## Goal\n" + ("u" * 400)
    )
    changed = make_context_match(
        "ctx-changed", score=0.8, content="## Goal\n" + ("c" * 400)
    )
    first = build_context_brief(
        query="suppress",
        matches=[unchanged, changed],
    )
    assert [entry["context_id"] for entry in first["entries"]] == [
        "ctx-same",
        "ctx-changed",
    ]

    second = build_context_brief(
        query="suppress",
        matches=[unchanged, changed],
        previously_delivered=[
            ("ctx-same", unchanged.chunk.content_hash),
            ("ctx-changed", changed.chunk.content_hash),
        ],
    )

    assert second["entries"] == []
    assert [marker["context_id"] for marker in second["already_delivered"]] == [
        "ctx-same",
        "ctx-changed",
    ]
    assert second["already_delivered"][0]["content_hash"] == (
        unchanged.chunk.content_hash
    )
    assert second["already_delivered"][0]["refetch"]["context_id"] == "ctx-same"
    assert second["already_delivered"][0]["refetch"]["query"] == "suppress"
    assert second["total_bytes"] < first["total_bytes"]

    changed_updated = make_context_match(
        "ctx-changed",
        score=0.8,
        content="## Goal\n" + ("n" * 400),
        chunk_index=2,
    )
    third = build_context_brief(
        query="suppress",
        matches=[unchanged, changed_updated],
        previously_delivered=[
            ("ctx-same", unchanged.chunk.content_hash),
            ("ctx-changed", changed.chunk.content_hash),
        ],
    )

    assert [entry["context_id"] for entry in third["entries"]] == ["ctx-changed"]
    assert third["entries"][0]["delivery_status"] == "changed"
    assert third["entries"][0]["content_hash"] == changed_updated.chunk.content_hash
    assert [marker["context_id"] for marker in third["already_delivered"]] == [
        "ctx-same",
    ]


def test_context_brief_marks_truncated_sections_with_delivered_bytes_and_refetch() -> (
    None
):
    goal_body = "한🙂" * 400
    content = f"## Goal\n{goal_body}\n\n## Constraints\nStay small."
    match = make_context_match("ctx-trunc", score=1.0, content=content, chunk_index=1)

    payload = build_context_brief(
        query="truncate",
        matches=[match],
        byte_budget=500,
    )

    entry = payload["entries"][0]
    truncated = [section for section in entry["sections"] if section["truncated"]]
    assert len(truncated) == 1
    section = truncated[0]
    assert section["heading"] == "Goal"
    assert section["delivered_bytes"] == len(section["text"].encode("utf-8"))
    assert section["delivered_bytes"] < len(goal_body.encode("utf-8"))
    assert section["text"]
    assert goal_body.startswith(section["text"])
    assert "🙂" in section["text"]
    assert goal_body not in payload["context_brief"]
    assert payload["total_bytes"] <= 500
    brief_text = payload["context_brief"]
    assert payload["total_bytes"] == len(brief_text.encode("utf-8"))
    assert payload["total_bytes"] > len(brief_text)
    assert payload["estimated_tokens"] == len(brief_text) // 4
    truncation_omissions = [
        record
        for record in payload["omitted"]
        if record["reason"] == "section_truncated"
    ]
    assert len(truncation_omissions) == 1
    assert truncation_omissions[0]["context_id"] == "ctx-trunc"
    assert truncation_omissions[0]["heading"] == "Goal"
    assert truncation_omissions[0]["refetch"]["query"] == "truncate"
    assert truncation_omissions[0]["refetch"]["chunk_id"] == "chunk-ctx-trunc-1"

    # Structure prevents re-feeding a brief as retrieval evidence: the input
    # type is the ContextSearchMatch read model, never a brief payload, so
    # generating a brief from a brief-shaped input is a static type error
    # (enforced by pyrefly) and brief-derived content cannot grow the pack.


def test_context_payload_slims_promoted_and_none_metadata_and_excludes_none_fields() -> (
    None
):
    match = make_context_match(
        "obsidian:ctx-slim",
        metadata=ContextMetadataPayload(
            provenance={
                "artifact_refs": ["artifact://test-results.json"],
                "evidence_refs": [],
            },
            lifecycle_status="current",
            canonical_context_id="ctx-slim",
        ),
    )
    match.context.context_metadata["supersedes_context_id"] = None
    match.context.context_metadata["superseded_by_context_id"] = None
    match.context.context_metadata["lifecycle"] = {"status": "CURRENT"}
    match.context.context_metadata["relative_path"] = "Alexandria/Contexts/slim.md"

    payload = context_payload(match.context)
    serialized = ContextSearchMatchResponse.model_validate(
        match_payload(match)
    ).model_dump(mode="json")

    # Internal ContextRecord.context_metadata stays untouched.
    assert "provenance" in match.context.context_metadata
    assert "canonical_context_id" in match.context.context_metadata
    assert "lifecycle_status" in match.context.context_metadata
    assert match.context.context_metadata["supersedes_context_id"] is None

    # Serialized metadata omits promoted keys and None entries.
    assert payload["metadata"] == {"relative_path": "Alexandria/Contexts/slim.md"}
    serialized_context = serialized["context"]
    assert serialized_context["metadata"] == {
        "relative_path": "Alexandria/Contexts/slim.md"
    }
    assert serialized_context["canonical_context_id"] == "ctx-slim"
    assert serialized_context["lifecycle_status"] == "CURRENT"

    # Nullable optional fields with None values are omitted on serialized schemas.
    for omitted_key in (
        "memory_function",
        "agent_id",
        "user_id",
        "session_id",
        "restore_prompt",
        "last_accessed_at",
        "expires_at",
        "archived_at",
    ):
        assert omitted_key not in serialized_context
    for omitted_prov_key in ("source_run_id", "external_run_id", "confidence"):
        assert omitted_prov_key not in serialized_context["provenance"]
    for omitted_life_key in (
        "content_hash",
        "version",
        "supersedes_context_id",
        "superseded_by_context_id",
    ):
        assert omitted_life_key not in serialized_context["lifecycle"]
