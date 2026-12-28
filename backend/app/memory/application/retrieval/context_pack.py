"""Select and annotate the ranked matches that feed the Context brief."""

from __future__ import annotations

from collections.abc import Iterator, Sequence

from app.memory.application.retrieval.context_retrieval_metadata import (
    canonical_context_id,
)
from app.memory.domain.entities.context_read_models import ContextSearchMatch
from app.memory.domain.types.context_payload_types import MAX_CONTEXTS_PER_BRIEF
from app.shared.types.extra_types import JSONValue

_PACK_LIFECYCLE_STATUSES = frozenset({"active", "current"})


def select_pack_matches(
    matches: Sequence[ContextSearchMatch],
) -> list[ContextSearchMatch]:
    """Deduplicate active retrieval matches by canonical context in input order.

    Returns:
        Up to MAX_CONTEXTS_PER_BRIEF eligible matches preserving input order.
    """
    selected: list[ContextSearchMatch] = []
    seen_context_keys: set[str] = set()
    for match in matches:
        context = match.context
        lifecycle_status = context.context_metadata.get("lifecycle_status")
        if context.is_archived or (
            isinstance(lifecycle_status, str)
            and lifecycle_status.lower() not in _PACK_LIFECYCLE_STATUSES
        ):
            continue
        context_key = canonical_context_id(context)
        if context_key in seen_context_keys:
            continue
        seen_context_keys.add(context_key)
        selected.append(match)
        if len(selected) >= MAX_CONTEXTS_PER_BRIEF:
            break
    return selected


def evidence_references(match: ContextSearchMatch) -> list[str]:
    """Keep the first twenty distinct, bounded references in source order."""
    references: dict[str, None] = {}
    for reference in _references(match):
        key = reference if len(reference) <= 300 else reference[:299] + "…"
        references[key] = None
        if len(references) == 20:
            break
    return list(references)


def _references(match: ContextSearchMatch) -> Iterator[str]:
    metadata = match.context.context_metadata
    yield from _reference_values(metadata.get("artifact_refs"))
    yield from _reference_values(metadata.get("evidence_refs"))
    provenance = metadata.get("provenance")
    if isinstance(provenance, dict):
        yield from _reference_values(provenance.get("artifact_refs"))
        yield from _reference_values(provenance.get("evidence_refs"))
    for item in match.graph_evidence:
        yield item.evidence_ref


def _reference_values(value: JSONValue | None) -> Iterator[str]:
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        for item in value:
            if isinstance(item, str) and item.strip():
                yield item
