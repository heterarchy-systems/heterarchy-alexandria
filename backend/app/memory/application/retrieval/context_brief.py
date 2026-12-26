"""Budgeted model-delivery brief with repetition suppression over Context Packs.

The brief is derived from retrieval matches and carries no id of its own, so it
can never re-enter retrieval as evidence or grow the pack. Everything omitted or
truncated is listed in ``omitted`` with the reference that re-fetches it.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence

from app.memory.application.retrieval.context_brief_markdown import (
    BriefSection,
    BudgetedMarkdown,
    append_frame,
    delivery_order,
    parse_sections,
    truncate_to_bytes,
)
from app.memory.application.retrieval.context_pack import (
    evidence_references,
    select_pack_matches,
)
from app.memory.application.retrieval.context_retrieval_metadata import (
    retrieval_metadata,
)
from app.memory.domain.entities.context_read_models import ContextSearchMatch
from app.memory.domain.event_enum.context_enums import (
    ContextBriefDeliveryStatus,
    ContextBriefOmissionReason,
)
from app.memory.domain.types.context_payload_types import (
    MAX_CONTEXT_BRIEF_BYTES,
    MAX_CONTEXTS_PER_BRIEF,
    ContextBriefAlreadyDeliveredPayload,
    ContextBriefEntryPayload,
    ContextBriefOmissionPayload,
    ContextBriefPayload,
    ContextBriefSectionPayload,
    ContextRefetchReferencePayload,
)
from app.shared.exceptions.memory_context_exceptions import (
    MemoryContextBriefBudgetError,
)
from app.shared.serialization.orjson_codec import dumps_json

# Backstop cap over the whole serialized response (body + refs + omission
# metadata). Transparency records are never silently dropped to fit, so a
# payload that would exceed this cap fails with a typed budget error.
MAX_CONTEXT_BRIEF_TOTAL_SERIALIZATION_BYTES = 262_144


def build_context_brief(
    query: str,
    matches: list[ContextSearchMatch],
    *,
    byte_budget: int = MAX_CONTEXT_BRIEF_BYTES,
    record_budget: int = MAX_CONTEXTS_PER_BRIEF,
    previously_delivered: Sequence[tuple[str, str]] = (),
    suppression_hashes_by_context_id: Mapping[str, frozenset[str]] | None,
) -> ContextBriefPayload:
    """Build a budgeted model-delivery brief from retrieval matches.

    Reuses Context Pack dedupe/ordering, suppresses unchanged
    ``(context_id, content_hash)`` pairs, and delivers core HANDOFF sections first.

    Args:
        query: Search query text shared with the retrieval call site.
        byte_budget: Maximum rendered utf-8 byte count.
        previously_delivered: ``(context_id, content_hash)`` pairs delivered
            to the same consumer by earlier briefs.
        suppression_hashes_by_context_id: Optional map from ``context_id`` to
            full (non-partial) hashes eligible for unchanged suppression.

    Raises:
        ValueError: If either budget is negative.
        MemoryContextBriefBudgetError: When no candidate entry can be
            delivered within the budgets, or when the total serialized
            payload (body + refs + omission metadata) would exceed
            ``MAX_CONTEXT_BRIEF_TOTAL_SERIALIZATION_BYTES``.
    """
    if byte_budget < 0 or record_budget < 0:
        raise ValueError("brief budgets must be non-negative")
    delivered_hashes = dict(previously_delivered)
    selected = select_pack_matches(matches)
    render = BudgetedMarkdown(byte_budget)
    entries: list[ContextBriefEntryPayload] = []
    already_delivered: list[ContextBriefAlreadyDeliveredPayload] = []
    omitted: list[ContextBriefOmissionPayload] = []

    append_frame(render, "# Alexandria Context Brief")
    append_frame(render, "")
    append_frame(render, f"Query: {truncate_to_bytes(query, 500)}")

    for match in selected:
        refetch = _refetch_reference(match, query)
        context_id = match.context.id
        content_hash = match.chunk.content_hash
        previous_hash = delivered_hashes.get(context_id)
        valid_hashes = (
            suppression_hashes_by_context_id.get(context_id, frozenset({content_hash}))
            if suppression_hashes_by_context_id is not None
            else frozenset({content_hash})
        )
        if (
            previous_hash is not None
            and not previous_hash.startswith("partial:")
            and previous_hash in valid_hashes
        ):
            marker = ContextBriefAlreadyDeliveredPayload(
                context_id=context_id,
                content_hash=previous_hash,
                refetch=refetch,
            )
            already_delivered.append(marker)
            continue
        if len(entries) >= record_budget:
            omitted.append(
                _omission(refetch, ContextBriefOmissionReason.RECORD_BUDGET, None)
            )
            continue
        delivery_status = (
            ContextBriefDeliveryStatus.CHANGED
            if previous_hash is not None
            else ContextBriefDeliveryStatus.NEW
        )
        entry = _build_entry(
            render,
            entry_number=len(entries) + 1,
            match=match,
            delivery_status=delivery_status,
            refetch=refetch,
            omitted=omitted,
        )
        if entry is None:
            continue
        entries.append(entry)

    _append_transparency_sections(render, already_delivered, omitted)
    brief_text = render.render()
    payload = ContextBriefPayload(
        query=query,
        byte_budget=byte_budget,
        record_budget=record_budget,
        total_bytes=len(brief_text.encode("utf-8")),
        estimated_tokens=len(brief_text) // 4,
        entries=entries,
        already_delivered=already_delivered,
        omitted=omitted,
        context_brief=brief_text,
    )
    _enforce_budget_contract(payload)
    return payload


def _enforce_budget_contract(payload: ContextBriefPayload) -> None:
    """Fail closed when the rendered brief violates the delivery contract.

    A request whose budget cannot deliver any candidate entry is a typed
    budget error, never an empty success; suppressed unchanged entries and
    absent matches stay legitimate empty deliveries. The total serialized
    response (body + refs + omission metadata) must also stay within the
    hard serialization cap.

    Raises:
        MemoryContextBriefBudgetError: When no candidate entry fit the
            budgets or the serialized payload exceeds the total cap.
    """
    undelivered = any(
        record["reason"]
        in (
            ContextBriefOmissionReason.BYTE_BUDGET,
            ContextBriefOmissionReason.RECORD_BUDGET,
        )
        for record in payload["omitted"]
    )
    if undelivered and not payload["entries"]:
        raise MemoryContextBriefBudgetError(
            "Context brief budget cannot deliver any entry: "
            f"byte_budget={payload['byte_budget']} "
            f"record_budget={payload['record_budget']}"
        )
    serialized_bytes = len(dumps_json(payload))
    if serialized_bytes > MAX_CONTEXT_BRIEF_TOTAL_SERIALIZATION_BYTES:
        raise MemoryContextBriefBudgetError(
            "Context brief serialized payload exceeds the total cap: "
            f"{serialized_bytes} > {MAX_CONTEXT_BRIEF_TOTAL_SERIALIZATION_BYTES} bytes"
        )


_PARTIAL_HASH_PLACEHOLDER = f"partial:{'0' * 64}"


def _entry_header_lines(
    *,
    heading: str,
    context_id: str,
    delivery_status: ContextBriefDeliveryStatus,
    content_hash: str,
    score: float,
) -> list[str]:
    """Build the rendered metadata header lines for one brief entry."""
    return [
        heading,
        f"- context_id: {context_id}",
        f"- delivery_status: {delivery_status}",
        f"- content_hash: {content_hash}",
        f"- score: {score:.4f}",
    ]


def _lines_byte_cost(render: BudgetedMarkdown, lines: Sequence[str]) -> int:
    """Return the exact UTF-8 byte cost of appending a sequence of lines."""
    if not lines:
        return 0
    return sum(len(line.encode("utf-8")) + 1 for line in lines) - (
        0 if render.append_overhead() else 1
    )


def _partial_content_hash(sections: Sequence[ContextBriefSectionPayload]) -> str:
    """Compute a deterministic partial delivery digest distinct from full hashes."""
    digest_input = "\n".join(
        f"{section['heading']}\x00{section['text']}" for section in sections
    ).encode("utf-8")
    return f"partial:{hashlib.sha256(digest_input).hexdigest()}"


def _build_entry(
    render: BudgetedMarkdown,
    *,
    entry_number: int,
    match: ContextSearchMatch,
    delivery_status: ContextBriefDeliveryStatus,
    refetch: ContextRefetchReferencePayload,
    omitted: list[ContextBriefOmissionPayload],
) -> ContextBriefEntryPayload | None:
    """Render one brief entry under the byte budget without ghost headers.

    Args:
        render: Budgeted renderer shared by the whole brief.
        omitted: Omission sink shared by the whole brief.

    Returns:
        Delivered entry payload, or None when no section can fit within budget.
    """
    context_id = match.context.id
    heading = f"### {entry_number}. {truncate_to_bytes(match.context.title, 200)}"

    def prefix(content_hash: str) -> list[str]:
        """Return the entry header, preceded by the list heading for the first entry."""
        return [
            *(("", "## Entries") if entry_number == 1 else ()),
            *_entry_header_lines(
                heading=heading,
                context_id=context_id,
                delivery_status=delivery_status,
                content_hash=content_hash,
                score=match.score,
            ),
            "",
        ]

    sections = [
        section
        for section in delivery_order(parse_sections(match.chunk.content))
        if section.heading or section.text
    ]
    content_hash = match.chunk.content_hash
    lines = [_section_frame(section) + section.text for section in sections]
    delivered = [
        _delivered_section(section, section.text, truncated=False)
        for section in sections
    ]
    section_omissions: list[ContextBriefOmissionPayload] = []
    if sections and not render.fits_all([*prefix(content_hash), *lines]):
        # The digest depends on what fits, so size the header with a placeholder.
        placeholder = prefix(_PARTIAL_HASH_PLACEHOLDER)
        if render.fits_all(placeholder):
            lines, delivered, section_omissions = _fit_sections(
                sections,
                room=render.remaining() - _lines_byte_cost(render, placeholder),
                refetch=refetch,
            )
            content_hash = _partial_content_hash(delivered)
        else:
            delivered = []
    if not delivered:
        omitted.append(_omission(refetch, ContextBriefOmissionReason.BYTE_BUDGET, None))
        return None

    for line in (*prefix(content_hash), *lines):
        render.append(line)
    omitted.extend(section_omissions)
    return ContextBriefEntryPayload(
        context_id=context_id,
        title=match.context.title,
        score=match.score,
        content_hash=content_hash,
        delivery_status=delivery_status,
        sections=delivered,
    )


def _fit_sections(
    sections: Sequence[BriefSection],
    room: int,
    refetch: ContextRefetchReferencePayload,
) -> tuple[
    list[str], list[ContextBriefSectionPayload], list[ContextBriefOmissionPayload]
]:
    """Deliver whole sections, then truncated ones, and record what did not fit."""
    lines: list[str] = []
    delivered: list[ContextBriefSectionPayload] = []
    omissions: list[ContextBriefOmissionPayload] = []
    for section in sections:
        frame = _section_frame(section)
        text = section.text
        truncated = len((frame + text).encode("utf-8")) + 1 > room
        if truncated:
            text = truncate_to_bytes(text, room - 1 - len(frame.encode("utf-8")))
            omissions.append(
                _omission(
                    refetch,
                    ContextBriefOmissionReason.SECTION_TRUNCATED
                    if text
                    else ContextBriefOmissionReason.BYTE_BUDGET,
                    section.heading or None,
                )
            )
            if not text:
                continue
        lines.append(frame + text)
        room -= len(lines[-1].encode("utf-8")) + 1
        delivered.append(_delivered_section(section, text, truncated=truncated))
    return lines, delivered, omissions


def _section_frame(section: BriefSection) -> str:
    return f"#### {section.heading}\n" if section.heading else ""


def _delivered_section(
    section: BriefSection, text: str, *, truncated: bool
) -> ContextBriefSectionPayload:
    return ContextBriefSectionPayload(
        heading=section.heading,
        text=text,
        truncated=truncated,
        delivered_bytes=len(text.encode("utf-8")),
    )


def _omission(
    refetch: ContextRefetchReferencePayload,
    reason: ContextBriefOmissionReason,
    heading: str | None,
) -> ContextBriefOmissionPayload:
    return ContextBriefOmissionPayload(
        context_id=refetch["context_id"],
        reason=reason,
        heading=heading,
        refetch=refetch,
    )


def _refetch_reference(
    match: ContextSearchMatch,
    query: str,
) -> ContextRefetchReferencePayload:
    """Build the exact re-fetch reference for one match."""
    metadata = retrieval_metadata(match)
    return ContextRefetchReferencePayload(
        context_id=match.context.id,
        canonical_context_id=metadata.canonical_context_id,
        query=query,
        retrieval_strategy=metadata.retrieval_strategy,
        chunk_id=match.chunk.id,
        evidence_refs=evidence_references([match]),
    )


def _append_transparency_sections(
    render: BudgetedMarkdown,
    already_delivered: list[ContextBriefAlreadyDeliveredPayload],
    omitted: list[ContextBriefOmissionPayload],
) -> None:
    """Render the already-delivered and omitted transparency sections.

    Args:
        render: Budgeted renderer shared by the whole brief.
    """
    if already_delivered:
        append_frame(render, "")
        append_frame(render, "## Already Delivered")
        for marker in already_delivered:
            refetch = marker["refetch"]
            append_frame(
                render,
                (
                    f"- context_id: {marker['context_id']} "
                    f"content_hash: {marker['content_hash']} "
                    f"status: unchanged since last delivery; re-fetch: "
                    f"query={refetch['query']} "
                    f"strategy={refetch['retrieval_strategy'].value} "
                    f"chunk_id={refetch['chunk_id'] or 'none'}"
                ),
            )
    if omitted:
        append_frame(render, "")
        append_frame(render, "## Omitted")
        for record in omitted:
            refetch = record["refetch"]
            heading = record["heading"] or "none"
            evidence = ",".join(refetch["evidence_refs"]) or "none"
            append_frame(
                render,
                (
                    f"- context_id: {record['context_id']} reason: {record['reason']} "
                    f"section: {heading}; re-fetch: query={refetch['query']} "
                    f"strategy={refetch['retrieval_strategy'].value} "
                    f"context_id={refetch['context_id']} "
                    f"chunk_id={refetch['chunk_id'] or 'none'} "
                    f"evidence_refs={evidence}"
                ),
            )
