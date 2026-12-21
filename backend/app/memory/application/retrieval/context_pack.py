"""Select and annotate the ranked matches that feed the Context brief."""

from __future__ import annotations

from collections.abc import Sequence

from app.memory.application.retrieval.context_retrieval_metadata import (
    canonical_context_id,
)
from app.memory.domain.entities.context_read_models import ContextSearchMatch
from app.shared.types.extra_types import JSONValue

MAX_CONTEXTS_PER_PACK = 10

_PACK_LIFECYCLE_STATUSES = frozenset({"active", "current"})


def select_pack_matches(
    matches: list[ContextSearchMatch],
) -> list[ContextSearchMatch]:
    """Deduplicate active retrieval matches by canonical context in input order.

    Args:
        matches: Candidate context search matches in upstream rank order.

    Returns:
        Up to MAX_CONTEXTS_PER_PACK eligible matches preserving input order.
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
        if len(selected) >= MAX_CONTEXTS_PER_PACK:
            break
    return selected


def evidence_references(matches: list[ContextSearchMatch]) -> list[str]:
    """Collect deduplicated artifact, provenance, and graph evidence references.

    Args:
        matches: Selected context search matches.

    Returns:
        Up to 20 deduplicated and length-bounded evidence reference strings.
    """
    references: list[str] = []
    for match in matches:
        metadata = match.context.context_metadata
        references.extend(_reference_values(metadata.get("artifact_refs")))
        references.extend(_reference_values(metadata.get("evidence_refs")))
        provenance = metadata.get("provenance")
        if isinstance(provenance, dict):
            references.extend(_reference_values(provenance.get("artifact_refs")))
            references.extend(_reference_values(provenance.get("evidence_refs")))
        references.extend(item.evidence_ref for item in match.graph_evidence)
    return list(dict.fromkeys(_trim_text(reference, 300) for reference in references))[
        :20
    ]


def _reference_values(value: JSONValue | None) -> list[str]:
    """Extract non-empty string items from a metadata reference sequence.

    Args:
        value: Raw metadata field value.

    Returns:
        List of non-empty string references.
    """
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        return []
    return [item for item in value if isinstance(item, str) and item.strip()]


def _trim_text(value: str, limit: int) -> str:
    """Truncate text to at most limit characters with an ellipsis suffix.

    Args:
        value: Input string to bound.
        limit: Maximum character length.

    Returns:
        Original or truncated string within the character limit.
    """
    if limit <= 0:
        return ""
    if len(value) <= limit:
        return value
    if limit == 1:
        return "…"
    return f"{value[: limit - 1]}…"
