"""Contract test for the Rust compile plan across the real extension boundary."""

from __future__ import annotations

from app.shared.infrastructure.native_compute.native_compile_plan import (
    COMPILE_PLAN_CONTRACT_VERSION,
    CompileDocumentWire,
    PreviousDocumentStateWire,
    create_native_compile_plan_provider,
)


def _document(relative_path: str, source_hash: str) -> CompileDocumentWire:
    return {
        "relative_path": relative_path,
        "note_id": f"note-{relative_path}",
        "title": "Sample Note",
        "alexandria_type": "job_plan",
        "status": "active",
        "aliases": [],
        "source_hash": source_hash,
        "chunk_hashes": [source_hash],
        "edges": [],
        "manifest_candidate": None,
    }


def _previous_document(
    relative_path: str, source_hash: str
) -> PreviousDocumentStateWire:
    return {
        "note_id": f"note-{relative_path}",
        "relative_path": relative_path,
        "source_hash": source_hash,
        "chunk_hashes": [source_hash],
        "edge_ids": [],
    }


def test_compile_plan_detects_changed_added_and_removed_documents() -> None:
    """New and changed notes become upserts, deleted ones removals, the rest nothing."""
    plan = create_native_compile_plan_provider().compile(
        policy={
            "chunk_max_chars": 600,
            "chunk_overlap_chars": 80,
            "embedding_fingerprint_key": "embed-v1",
        },
        current_documents=[
            _document("Contexts/added.md", "hash-added"),
            _document("Contexts/changed.md", "hash-new"),
            _document("Contexts/unchanged.md", "hash-same"),
        ],
        previous={
            "embedding_fingerprint_key": "embed-v1",
            "documents": [
                _previous_document("Contexts/unchanged.md", "hash-same"),
                _previous_document("Contexts/changed.md", "hash-old"),
                _previous_document("Contexts/removed.md", "hash-removed"),
            ],
        },
    )

    assert plan["contract_version"] == COMPILE_PLAN_CONTRACT_VERSION
    assert {
        upsert["relative_path"]: upsert["action"] for upsert in plan["upserts"]
    } == {
        "Contexts/added.md": "ADDED",
        "Contexts/changed.md": "UPDATED",
    }
    assert all(upsert["embedding"]["action"] == "REEMBED" for upsert in plan["upserts"])
    assert [removal["relative_path"] for removal in plan["removals"]] == [
        "Contexts/removed.md"
    ]
