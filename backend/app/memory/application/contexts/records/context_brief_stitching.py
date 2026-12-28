"""Sibling-chunk stitching (±1) for Context Briefs."""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from dataclasses import replace

from app.memory.domain.entities.context_read_models import (
    ContextChunkRecord,
    ContextSearchMatch,
)
from app.memory.domain.repositories.contexts.context_retrieval_kernel_provider import (
    ContextStitchCandidateInput,
    IContextRetrievalKernelProvider,
)
from app.memory.domain.repositories.contexts.context_sibling_chunk_reader import (
    ContextChunkNeighbors,
)


def apply_brief_stitching(
    *,
    selected: list[ContextSearchMatch],
    neighbors_by_chunk_id: dict[str, ContextChunkNeighbors],
    previously_delivered: Sequence[tuple[str, str]],
    retrieval_kernel_provider: IContextRetrievalKernelProvider,
    byte_budget: int,
    record_budget: int,
) -> tuple[list[ContextSearchMatch], set[str]]:
    """Plan and assemble ±1 stitched chunks for unsuppressed brief candidates.

    Args:
        neighbors_by_chunk_id: Adjacent ±1 chunks keyed by seed chunk ID.
        previously_delivered: Prior ``(context_id, content_hash)`` deliveries.
        byte_budget: Maximum UTF-8 byte budget for the brief.

    Returns:
        Stitched matches and IDs of unchanged deliveries excluded from planning.
    """
    if not neighbors_by_chunk_id:
        return selected, set()
    delivered_hashes = dict(previously_delivered)
    unchanged: set[str] = set()
    unsuppressed_indices: list[int] = []
    stitch_inputs: list[ContextStitchCandidateInput] = []

    for index, match in enumerate(selected):
        neighbors = neighbors_by_chunk_id.get(match.chunk.id)
        prev_chunk = neighbors.prev_chunk if neighbors is not None else None
        next_chunk = neighbors.next_chunk if neighbors is not None else None
        previous_hash = delivered_hashes.get(match.context.id)
        if (
            previous_hash is not None
            and not previous_hash.startswith("partial:")
            and _matches_delivery(previous_hash, match.chunk, prev_chunk, next_chunk)
        ):
            unchanged.add(match.context.id)
            continue
        seed_heading = (match.chunk.heading or "").strip()
        unsuppressed_indices.append(index)
        stitch_inputs.append(
            ContextStitchCandidateInput(
                seed_bytes=len(match.chunk.content.encode("utf-8")),
                prev_bytes=(
                    len(prev_chunk.content.encode("utf-8"))
                    if prev_chunk is not None
                    else None
                ),
                next_bytes=(
                    len(next_chunk.content.encode("utf-8"))
                    if next_chunk is not None
                    else None
                ),
                prev_same_heading=(
                    prev_chunk is not None
                    and (prev_chunk.heading or "").strip() == seed_heading
                ),
                next_same_heading=(
                    next_chunk is not None
                    and (next_chunk.heading or "").strip() == seed_heading
                ),
            )
        )

    if not any(
        item.prev_bytes is not None or item.next_bytes is not None
        for item in stitch_inputs
    ):
        return selected, unchanged

    plans = retrieval_kernel_provider.plan_stitched_chunks(
        stitch_inputs,
        byte_budget=byte_budget,
        record_budget=record_budget,
        max_chunks_per_context=3,
        max_context_byte_share_pct=40,
    )
    updated = list(selected)
    for match_index, plan in zip(unsuppressed_indices, plans, strict=True):
        if not plan.include_seed or (not plan.include_prev and not plan.include_next):
            continue
        match = updated[match_index]
        neighbors = neighbors_by_chunk_id.get(match.chunk.id)
        if neighbors is None:
            continue
        ordered_chunks = [
            chunk
            for chunk in (
                neighbors.prev_chunk if plan.include_prev else None,
                match.chunk,
                neighbors.next_chunk if plan.include_next else None,
            )
            if chunk is not None
        ]
        if len(ordered_chunks) <= 1:
            continue
        stitched_content = _stitch_ordered_chunks(ordered_chunks)
        stitched_hash = _composite_chunk_hash(ordered_chunks)
        updated[match_index] = replace(
            match,
            chunk=replace(
                match.chunk,
                content=stitched_content,
                content_hash=stitched_hash,
                token_count=sum(chunk.token_count for chunk in ordered_chunks),
            ),
        )
    return updated, unchanged


def _matches_delivery(
    previous_hash: str,
    seed: ContextChunkRecord,
    prev_chunk: ContextChunkRecord | None,
    next_chunk: ContextChunkRecord | None,
) -> bool:
    """Check full deliveries under any prior neighbor budget, stopping on a match."""
    if previous_hash == seed.content_hash:
        return True
    if prev_chunk and previous_hash == _composite_chunk_hash((prev_chunk, seed)):
        return True
    if next_chunk and previous_hash == _composite_chunk_hash((seed, next_chunk)):
        return True
    return (
        prev_chunk is not None
        and next_chunk is not None
        and previous_hash == _composite_chunk_hash((prev_chunk, seed, next_chunk))
    )


def _composite_chunk_hash(chunks: Sequence[ContextChunkRecord]) -> str:
    """Compute the deterministic composite hash across ordered stitched chunks."""
    joined = ":".join(chunk.content_hash for chunk in chunks).encode("utf-8")
    return hashlib.sha256(joined).hexdigest()


def _stitch_ordered_chunks(chunks: Sequence[ContextChunkRecord]) -> str:
    """Join ascending sibling chunks with heading transitions only when needed."""
    parts: list[str] = []
    previous: ContextChunkRecord | None = None
    for chunk in chunks:
        heading = (chunk.heading or "").strip()
        prev_heading = (previous.heading or "").strip() if previous is not None else ""
        if (
            previous is not None
            and heading
            and heading != prev_heading
            and not chunk.content.lstrip().startswith("#")
        ):
            parts.append(f"## {heading}\n{chunk.content}")
        else:
            parts.append(chunk.content)
        previous = chunk
    return "\n\n".join(parts)
