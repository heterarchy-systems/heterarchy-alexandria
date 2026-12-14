"""Obsidian HTTP schema conversion tests."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.obsidian.domain.event_enum.obsidian_enums import (
    AlexandriaNoteType,
    ObsidianRelationType,
    ObsidianWriteMode,
)
from app.obsidian.interface.schemas.obsidian.notes.obsidian_note_schema import (
    ObsidianWriteNoteRequest,
)
from app.obsidian.interface.schemas.obsidian.obsidian_relation_schema import (
    ObsidianRelateRequestSchema,
)
from app.obsidian.interface.schemas.obsidian.obsidian_verified_upsert_schema import (
    ObsidianVerifiedUpsertRequestSchema,
)
from app.shared.serialization.orjson_codec import dumps_json


def test_obsidian_write_schema_restores_enum_contracts() -> None:
    """Pydantic enum-value schemas should still emit domain enum contracts."""
    write = ObsidianWriteNoteRequest.model_validate_json(
        dumps_json(
            {
                "title": "Smoke",
                "body": "body",
                "alexandria_type": "job_plan",
                "match_by": "path",
            }
        )
    )

    command = write.to_write_command(ObsidianWriteMode.CREATE)
    assert write.upsert is False
    assert command.note.alexandria_type is AlexandriaNoteType.JOB_PLAN
    assert command.write_mode is ObsidianWriteMode.CREATE

    upsert_write = ObsidianWriteNoteRequest.model_validate_json(
        dumps_json(
            {
                "title": "Smoke",
                "body": "body",
                "alexandria_type": "job_plan",
                "match_by": "path",
                "upsert": True,
            }
        )
    )
    assert upsert_write.upsert is True

    with pytest.raises(ValidationError):
        ObsidianWriteNoteRequest.model_validate_json(
            dumps_json(
                {
                    "title": "Smoke",
                    "body": "body",
                    "alexandria_type": "job_plan",
                    "match_by": "path",
                    "idempotency_key": "retired-ordinary-key",
                }
            )
        )


def test_obsidian_high_level_schemas_normalize_uppercase_sha256_hashes() -> None:
    """Uppercase SHA-256 CAS hashes normalize to lowercase 64-hex digests."""
    relate = ObsidianRelateRequestSchema.model_validate_json(
        dumps_json(
            {
                "source_note_id": "src-1",
                "target_note_id": "dst-1",
                "relation": "supports",
                "idempotency_key": "rel-1",
                "expected_source_hash": "ABCDEF01" * 8,
            }
        )
    ).to_command()
    upsert = ObsidianVerifiedUpsertRequestSchema.model_validate_json(
        dumps_json(
            {
                "identity": {
                    "project": "proj",
                    "report": "daily",
                    "date": "2026-09-01",
                    "entity": "core",
                },
                "title": "Report",
                "body": "# Report",
                "alexandria_type": "context",
                "idempotency_key": "ups-1",
                "expected_content_hash": "FEDCBA98" * 8,
            }
        )
    ).to_command()

    assert relate.relation is ObsidianRelationType.SUPPORTS
    assert relate.expected_source_hash == "abcdef01" * 8
    assert upsert.expected_content_hash == "fedcba98" * 8


def test_obsidian_write_schema_normalizes_metadata_at_http_boundary() -> None:
    """HTTP writes should produce typed, canonical metadata before the service."""
    request = ObsidianWriteNoteRequest.model_validate_json(
        dumps_json(
            {
                "title": "Metadata Integrity",
                "body": "# Metadata Integrity",
                "alexandria_type": "context",
                "match_by": "path",
                "tags": " Evidence Intelligence ",
                "frontmatter": {
                    "artifact_refs": ["artifact-1", "artifact-1", "artifact-2"],
                    "evidence_refs": ["evidence-1", "evidence-2"],
                    "source_of_truth": True,
                },
            }
        )
    )

    command = request.to_command()

    assert command.tags == ("Evidence Intelligence",)
    assert command.frontmatter["artifact_refs"] == ["artifact-1", "artifact-2"]
    assert command.frontmatter["evidence_refs"] == ["evidence-1", "evidence-2"]
    assert command.frontmatter["source_of_truth"] is True


@pytest.mark.parametrize(
    "value",
    ["('evidence-1', 'evidence-2')", "()", '["evidence-1"]'],
)
def test_obsidian_write_schema_rejects_serialized_collection_literals(
    value: str,
) -> None:
    """HTTP writes must reject serialized collection literal strings."""
    with pytest.raises(ValidationError):
        ObsidianWriteNoteRequest.model_validate_json(
            dumps_json(
                {
                    "title": "Metadata Integrity",
                    "body": "# Metadata Integrity",
                    "alexandria_type": "context",
                    "match_by": "path",
                    "frontmatter": {"evidence_refs": value},
                }
            )
        )


@pytest.mark.parametrize("value", ["yes", "1", 1, "true"])
def test_obsidian_write_schema_rejects_ambiguous_boolean_metadata(
    value: str | int,
) -> None:
    """HTTP writes accept only JSON booleans for Boolean fields."""
    with pytest.raises(ValidationError):
        ObsidianWriteNoteRequest.model_validate_json(
            dumps_json(
                {
                    "title": "Metadata Integrity",
                    "body": "# Metadata Integrity",
                    "alexandria_type": "context",
                    "match_by": "path",
                    "frontmatter": {"source_of_truth": value},
                }
            )
        )
