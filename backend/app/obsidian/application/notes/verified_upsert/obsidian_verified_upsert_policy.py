"""Pure normalization, identity, and provenance policy for verified upsert."""

from __future__ import annotations

import hashlib
import re
from dataclasses import replace
from datetime import UTC, datetime
from typing import Final

from app.obsidian.application.graph.relations.obsidian_graph_relation_contracts import (
    ALEXANDRIA_LINKS_END,
    ALEXANDRIA_LINKS_START,
)
from app.obsidian.application.notes.frontmatter.obsidian_frontmatter_redaction import (
    redacted_frontmatter,
)
from app.obsidian.domain.contracts.obsidian_verified_upsert import (
    ObsidianVerifiedUpsertRequest,
)
from app.obsidian.domain.entities.obsidian_note import ObsidianNote
from app.obsidian.domain.event_enum.obsidian_enums import AlexandriaNoteType
from app.shared.exceptions.obsidian_exceptions import ObsidianValidationError
from app.shared.serialization.orjson_codec import dumps_canonical_json
from app.shared.types.extra_types import JSONObject
from app.shared.utils.secret_redaction import redact_secret_text

_MANAGED_LINKS_PATTERN: Final[re.Pattern[str]] = re.compile(
    rf"\n?{re.escape(ALEXANDRIA_LINKS_START)}.*?{re.escape(ALEXANDRIA_LINKS_END)}",
    re.DOTALL,
)


def normalize_verified_upsert_request(
    request: ObsidianVerifiedUpsertRequest,
) -> ObsidianVerifiedUpsertRequest:
    """Normalize request text and validate its compare-and-swap token."""
    identity = request.identity
    normalized_identity = replace(
        identity,
        project=identity.project.strip(),
        report=identity.report.strip(),
        date=identity.date.strip(),
        entity=identity.entity.strip(),
        edition=None if identity.edition is None else identity.edition.strip(),
    )
    expected = request.expected_content_hash
    if expected is not None:
        expected = expected.strip().lower()
        if len(expected) != 64 or any(
            character not in "0123456789abcdef" for character in expected
        ):
            raise ObsidianValidationError(
                "expected_content_hash must be a SHA-256 hexadecimal digest"
            )
    tags = tuple(tag.strip() for tag in request.tags if tag.strip())
    return replace(
        request,
        identity=normalized_identity,
        title=request.title.strip(),
        idempotency_key=request.idempotency_key.strip(),
        expected_content_hash=expected,
        tags=tags,
        source=request.source.strip(),
        valid_from=request.valid_from.astimezone(UTC) if request.valid_from else None,
        available_at=(
            None
            if request.available_at is None
            else request.available_at.astimezone(UTC)
        ),
    )


def _context_fields(request: ObsidianVerifiedUpsertRequest) -> JSONObject:
    """Include only declared fields so old checkpoints and classifications survive."""
    fields: JSONObject = {}
    if request.available_at is not None:
        fields["available_at"] = request.available_at.isoformat()
    if request.valid_from is not None:
        fields["valid_from"] = request.valid_from.isoformat()
    if request.supersedes_context_id is not None:
        fields["supersedes_context_id"] = request.supersedes_context_id
    if request.context_kind is not None:
        fields["context_kind"] = request.context_kind.value
    if request.memory_function is not None:
        fields["memory_function"] = request.memory_function.value
    return fields


def verified_upsert_request_hash(request: ObsidianVerifiedUpsertRequest) -> str:
    """Hash the complete typed request without accepting opaque metadata."""
    provenance = request.provenance
    payload: JSONObject = {
        "identity": {
            "project": request.identity.project,
            "report": request.identity.report,
            "date": request.identity.date,
            "entity": request.identity.entity,
            "edition": request.identity.edition,
        },
        "title": request.title,
        "body": request.body,
        "alexandria_type": request.alexandria_type.value,
        "expected_content_hash": request.expected_content_hash,
        "tags": list(request.tags),
        "provenance": {
            "source_actor_id": provenance["source_actor_id"],
            "source_actor_type": (
                None
                if provenance["source_actor_type"] is None
                else provenance["source_actor_type"].value
            ),
            "source_run_id": provenance["source_run_id"],
            "external_run_id": provenance["external_run_id"],
            "artifact_refs": list(provenance["artifact_refs"]),
            "evidence_refs": list(provenance["evidence_refs"]),
            "confidence": (
                None
                if provenance["confidence"] is None
                else provenance["confidence"].value
            ),
        },
        "source": request.source,
    }
    payload.update(_context_fields(request))
    return hashlib.sha256(dumps_canonical_json(payload)).hexdigest()


def verified_upsert_frontmatter(
    request: ObsidianVerifiedUpsertRequest,
) -> JSONObject:
    """Create fixed identity/provenance frontmatter owned by the request."""
    provenance = request.provenance
    frontmatter: JSONObject = {
        "report_family": request.identity.report,
        "date": request.identity.date,
        "entity": request.identity.entity,
        "status": "active",
        "source_actor_id": provenance["source_actor_id"],
        "source_run_id": provenance["source_run_id"],
        "external_run_id": provenance["external_run_id"],
        "artifact_refs": list(provenance["artifact_refs"]),
        "evidence_refs": list(provenance["evidence_refs"]),
    }
    if request.alexandria_type is AlexandriaNoteType.CONTEXT:
        frontmatter["scope"] = "PROJECT" if request.identity.project else "GLOBAL"
    if request.identity.edition is not None:
        frontmatter["edition"] = request.identity.edition
    if provenance["source_actor_type"] is not None:
        frontmatter["source_actor_type"] = provenance["source_actor_type"].value
    if provenance["confidence"] is not None:
        frontmatter["confidence"] = provenance["confidence"].value
    frontmatter.update(_context_fields(request))
    return frontmatter


def verified_request_matches_note(
    request: ObsidianVerifiedUpsertRequest,
    note: ObsidianNote,
) -> bool:
    """Compare stable logical/source fields while ignoring managed links."""
    frontmatter = note.frontmatter
    family = frontmatter.get("report_family") or frontmatter.get("report")
    return (
        _same_text(family, request.identity.report)
        and _same_text(frontmatter.get("date"), request.identity.date)
        and _same_text(frontmatter.get("entity"), request.identity.entity)
        and _same_optional_text(frontmatter.get("edition"), request.identity.edition)
        and note.is_shared_source(request.identity.project)
        and note.title == request.title
        and note.alexandria_type is request.alexandria_type
        and tuple(note.tags) == tuple(request.tags)
        and _same_text(note.source, request.source)
        and _canonical_body(note.body) == _canonical_body(_persisted_body(request.body))
        and _same_provenance(frontmatter, request)
        and _same_timestamp(frontmatter.get("available_at"), request.available_at)
        and (
            request.valid_from is None
            or _same_timestamp(frontmatter.get("valid_from"), request.valid_from)
        )
        and (
            request.supersedes_context_id is None
            or frontmatter.get("supersedes_context_id") == request.supersedes_context_id
        )
        and (
            request.context_kind is None
            or frontmatter.get("context_kind") == request.context_kind
        )
        and (
            request.memory_function is None
            or frontmatter.get("memory_function") == request.memory_function
        )
    )


def _persisted_provenance(fields: JSONObject) -> JSONObject:
    """Return provenance fields as the note writer persists them after redaction.

    The writer redacts every frontmatter string, so long paths or run ids are
    stored redacted. Blocked content is rejected by the writer before storage.
    """
    try:
        redacted, _warnings = redacted_frontmatter(fields)
    except ObsidianValidationError:
        return fields
    return redacted


def _same_provenance(
    frontmatter: JSONObject,
    request: ObsidianVerifiedUpsertRequest,
) -> bool:
    """Compare only typed provenance fields owned by the request."""
    provenance = request.provenance
    expected = _persisted_provenance(
        {
            "source_actor_id": provenance["source_actor_id"],
            "source_run_id": provenance["source_run_id"],
            "external_run_id": provenance["external_run_id"],
            "artifact_refs": list(provenance["artifact_refs"]),
            "evidence_refs": list(provenance["evidence_refs"]),
        }
    )
    for field_name, value in expected.items():
        if frontmatter.get(field_name) != value:
            return False
    actor_type = (
        None
        if provenance["source_actor_type"] is None
        else provenance["source_actor_type"].value
    )
    confidence = (
        None if provenance["confidence"] is None else provenance["confidence"].value
    )
    return (
        frontmatter.get("source_actor_type") == actor_type
        and frontmatter.get("confidence") == confidence
    )


def _persisted_body(body: str) -> str:
    """Return the body as the note writer persists it after secret redaction.

    The writer redacts secret-like content before storage, so a stored body that
    differs from the request only by that deterministic redaction is not drift.
    Blocked content is rejected by the writer and never reaches a comparison.
    """
    redaction = redact_secret_text(body)
    return body if redaction.blocked else redaction.redacted_content


def _canonical_body(value: str) -> str:
    """Ignore only the managed graph-link block during replay comparison."""
    return _MANAGED_LINKS_PATTERN.sub("", value).strip()


def _same_text(value: object, expected: str) -> bool:
    """Compare a frontmatter scalar to normalized text."""
    return isinstance(value, str) and " ".join(value.casefold().split()) == " ".join(
        expected.casefold().split()
    )


def _same_optional_text(value: object, expected: str | None) -> bool:
    """Compare optional frontmatter text without conflating omission and blank."""
    if expected is None:
        return value is None
    return _same_text(value, expected)


def _same_timestamp(value: object, expected: datetime | None) -> bool:
    """Compare explicit instants without conflating missing and dated evidence."""
    if expected is None:
        return value is None
    if not isinstance(value, str):
        return False
    try:
        return datetime.fromisoformat(value) == expected
    except ValueError:
        return False
