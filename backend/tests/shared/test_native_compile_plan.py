"""Contract tests for the authoritative Rust native compile plan."""

from __future__ import annotations

import pytest

from app.shared.infrastructure.native_compute.native_compile_plan import (
    COMPILE_PLAN_CONTRACT_VERSION,
    create_native_compile_plan_provider,
)

_POLICY_KEY = "embed-v1"


def _policy(fingerprint_key: str = _POLICY_KEY) -> dict:
    """Build one compile policy payload."""
    return {
        "chunk_max_chars": 600,
        "chunk_overlap_chars": 80,
        "embedding_fingerprint_key": fingerprint_key,
    }


def _document(relative_path: str, body: str, frontmatter: dict) -> dict:
    """Build one analyzed current document wire payload."""
    return {
        "relative_path": relative_path,
        "note_id": f"note-{relative_path}",
        "title": "Sample Note",
        "alexandria_type": "job_plan",
        "status": "active",
        "aliases": [],
        "text": f"---\n---\n\n{body}",
        "source_hash": "",
        "body": body,
        "frontmatter": frontmatter,
        "edge_seeds": [],
        "provided_chunks": None,
        "provided_edges": None,
        "manifest_candidate": None,
    }


def _previous_document(relative_path: str, source_hash: str) -> dict:
    """Build one previous compiled state payload."""
    return {
        "note_id": f"note-{relative_path}",
        "relative_path": relative_path,
        "source_hash": source_hash,
        "chunk_hashes": [source_hash],
        "edge_ids": [],
    }


@pytest.fixture(name="provider")
def provider_fixture() -> object:
    """Create the native compile-plan provider."""
    return create_native_compile_plan_provider()


def test_compile_plan_detects_changed_added_and_removed_documents(
    provider: object,
) -> None:
    """Compile plan emits upserts for new/changed notes and removals for deleted ones."""
    unchanged_doc = _document(
        "Contexts/unchanged.md",
        "body of Contexts/unchanged.md",
        {"id": "note-Contexts/unchanged.md"},
    )
    seed_plan = provider.compile(  # type: ignore[attr-defined]
        policy=_policy(),
        current_documents=[unchanged_doc],
        previous={"embedding_fingerprint_key": _POLICY_KEY, "documents": []},
    )
    seed_upsert = seed_plan["upserts"][0]
    previous = {
        "embedding_fingerprint_key": _POLICY_KEY,
        "documents": [
            {
                "note_id": seed_upsert["note_id"],
                "relative_path": seed_upsert["relative_path"],
                "source_hash": seed_upsert["source_hash"],
                "chunk_hashes": [
                    chunk["content_hash"] for chunk in seed_upsert["chunks"]
                ],
                "edge_ids": [edge["edge_id"] for edge in seed_upsert["edges"]],
            },
            _previous_document("Contexts/changed.md", "hash-old"),
            _previous_document("Contexts/removed.md", "hash-removed"),
        ],
    }
    current_documents = [
        _document(
            "Contexts/added.md", "body of added", {"id": "note-Contexts/added.md"}
        ),
        _document(
            "Contexts/changed.md",
            "body of changed",
            {"id": "note-Contexts/changed.md"},
        ),
        unchanged_doc,
    ]

    plan = provider.compile(  # type: ignore[attr-defined]
        policy=_policy(),
        current_documents=current_documents,
        previous=previous,
    )

    assert plan["contract_version"] == COMPILE_PLAN_CONTRACT_VERSION
    assert {u["relative_path"] for u in plan["upserts"]} == {
        "Contexts/added.md",
        "Contexts/changed.md",
    }
    assert {r["relative_path"] for r in plan["removals"]} == {"Contexts/removed.md"}
    assert {
        u["relative_path"]
        for u in plan["upserts"]
        if u["embedding"]["action"] == "REEMBED"
    } == {"Contexts/added.md", "Contexts/changed.md"}


def test_compile_plan_is_deterministic_across_repeated_calls(
    provider: object,
) -> None:
    """Same snapshots and policy must compile to the identical plan."""
    current_documents = [
        _document("Contexts/determinism.md", "stable body", {"id": "note-x"})
    ]
    previous = {
        "embedding_fingerprint_key": _POLICY_KEY,
        "documents": [],
    }
    first = provider.compile(  # type: ignore[attr-defined]
        policy=_policy(),
        current_documents=current_documents,
        previous=previous,
    )
    second = provider.compile(  # type: ignore[attr-defined]
        policy=_policy(),
        current_documents=current_documents,
        previous=previous,
    )
    assert first == second
    assert first["plan_fingerprint"] == second["plan_fingerprint"]


def test_compile_plan_is_noop_with_complete_previous_state(provider: object) -> None:
    """A persisted source/chunk/edge snapshot must make unchanged input a no-op."""
    current_documents = [
        _document("Contexts/noop.md", "stable body", {"id": "note-noop"})
    ]
    first = provider.compile(  # type: ignore[attr-defined]
        policy=_policy(),
        current_documents=current_documents,
        previous={"embedding_fingerprint_key": _POLICY_KEY, "documents": []},
    )
    assert len(first["upserts"]) == 1
    upsert = first["upserts"][0]
    previous = {
        "embedding_fingerprint_key": _POLICY_KEY,
        "documents": [
            {
                "note_id": upsert["note_id"],
                "relative_path": upsert["relative_path"],
                "source_hash": upsert["source_hash"],
                "chunk_hashes": [chunk["content_hash"] for chunk in upsert["chunks"]],
                "edge_ids": [edge["edge_id"] for edge in upsert["edges"]],
            }
        ],
    }

    second = provider.compile(  # type: ignore[attr-defined]
        policy=_policy(),
        current_documents=current_documents,
        previous=previous,
    )

    assert second["upserts"] == []
    assert second["removals"] == []


def test_compile_plan_reembeds_unchanged_document_when_fingerprint_changes(
    provider: object,
) -> None:
    """Embedding generation changes must not be hidden by an unchanged source."""
    current_documents = [
        _document("Contexts/embedding.md", "stable body", {"id": "note-embedding"})
    ]
    first = provider.compile(  # type: ignore[attr-defined]
        policy=_policy("embed-v1"),
        current_documents=current_documents,
        previous={"embedding_fingerprint_key": "embed-v1", "documents": []},
    )
    upsert = first["upserts"][0]
    previous = {
        "embedding_fingerprint_key": "embed-v1",
        "documents": [
            {
                "note_id": upsert["note_id"],
                "relative_path": upsert["relative_path"],
                "source_hash": upsert["source_hash"],
                "chunk_hashes": [chunk["content_hash"] for chunk in upsert["chunks"]],
                "edge_ids": [edge["edge_id"] for edge in upsert["edges"]],
            }
        ],
    }

    second = provider.compile(  # type: ignore[attr-defined]
        policy=_policy("embed-v2"),
        current_documents=current_documents,
        previous=previous,
    )

    assert len(second["upserts"]) == 1
    assert second["upserts"][0]["action"] == "EMBEDDING_ONLY"
    assert second["upserts"][0]["embedding"]["action"] == "REEMBED"
    assert second["removals"] == []
