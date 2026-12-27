"""Obsidian HTTP schema conversion tests."""

from __future__ import annotations


from app.obsidian.domain.event_enum.obsidian_enums import (
    ObsidianRelationType,
)
from app.obsidian.interface.schemas.obsidian.obsidian_relation_schema import (
    ObsidianRelateRequestSchema,
)
from app.obsidian.interface.schemas.obsidian.obsidian_verified_upsert_schema import (
    ObsidianVerifiedUpsertRequestSchema,
)
from app.shared.serialization.orjson_codec import dumps_json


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
