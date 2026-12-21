"""Recall filter reconstruction and ±1 sibling-chunk stitching for Context Briefs."""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from dataclasses import replace

from app.memory.domain.contracts.context_recall_contracts import (
    ContextRecallFilter,
    validated_scope_identity,
    with_all_projects,
)
from app.memory.domain.entities.context_read_models import (
    ContextChunkRecord,
    ContextSearchMatch,
)
from app.memory.domain.event_enum.context_enums import (
    ContextKind,
    ContextRecallLifecycleStatus,
    ContextScope,
)
from app.memory.domain.repositories.contexts.context_retrieval_kernel_provider import (
    ContextStitchCandidateInput,
    IContextRetrievalKernelProvider,
)
from app.memory.domain.repositories.contexts.context_sibling_chunk_reader import (
    ContextChunkNeighbors,
)
from app.shared.types.types_convert_utils import enum_value


def build_brief_recall_filter(
    *,
    limit: int,
    project: str | None,
    kind: ContextKind | None,
    include_scopes: Sequence[ContextScope] | None,
    workspace_id: str | None,
    agent_id: str | None,
    user_id: str | None,
    session_id: str | None,
    include_lifecycle_statuses: Sequence[ContextRecallLifecycleStatus] | None,
) -> ContextRecallFilter:
    """Reconstruct the validated recall filter matching ``ContextSearchExecutor``.

    Args:
        limit: Maximum matches requested.
        project: Optional project scope filter.
        kind: Optional Context kind filter.
        include_scopes: Optional scope filters.
        workspace_id: Optional workspace identifier.
        agent_id: Optional agent identifier.
        user_id: Optional user identifier.
        session_id: Optional session identifier.
        include_lifecycle_statuses: Optional administrative lifecycle filter.

    Returns:
        Validated Context recall filter for sibling-chunk queries.
    """
    resolved_kind = (
        enum_value(value=kind, enum_type=ContextKind, field_name="kind")
        if kind is not None
        else None
    )
    resolved_scopes = [
        enum_value(value=scope, enum_type=ContextScope, field_name="include_scopes")
        for scope in (include_scopes or ())
    ]
    if not resolved_scopes:
        resolved_scopes = (
            [ContextScope.GLOBAL]
            if project is None
            else [ContextScope.PROJECT, ContextScope.GLOBAL]
        )
    resolved_lifecycle: tuple[ContextRecallLifecycleStatus, ...] | None = None
    if include_lifecycle_statuses:
        resolved_lifecycle = tuple(
            enum_value(
                value=status,
                enum_type=ContextRecallLifecycleStatus,
                field_name="include_lifecycle_statuses",
            )
            for status in include_lifecycle_statuses
        )
    scope_filter = validated_scope_identity(
        include_scopes=tuple(resolved_scopes),
        project=project,
        workspace_id=workspace_id,
        agent_id=agent_id,
        user_id=user_id,
        session_id=session_id,
    )
    if not include_scopes and project is None:
        scope_filter = with_all_projects(scope_filter)
    return ContextRecallFilter(
        limit=limit,
        kind=resolved_kind,
        scope_identity=scope_filter,
        lifecycle_statuses=resolved_lifecycle,
    )


def apply_brief_stitching(
    *,
    selected: list[ContextSearchMatch],
    neighbors_by_chunk_id: dict[str, ContextChunkNeighbors],
    previously_delivered: Sequence[tuple[str, str]],
    retrieval_kernel_provider: IContextRetrievalKernelProvider,
    byte_budget: int,
    record_budget: int,
) -> tuple[list[ContextSearchMatch], dict[str, frozenset[str]]]:
    """Plan and assemble ±1 stitched chunks for unsuppressed brief candidates.

    Args:
        selected: Ranked seed matches chosen for brief assembly.
        neighbors_by_chunk_id: Adjacent ±1 chunks keyed by seed chunk ID.
        previously_delivered: Prior ``(context_id, content_hash)`` deliveries.
        retrieval_kernel_provider: Rust retrieval kernel planning stitched chunks.
        byte_budget: Maximum UTF-8 byte budget for the brief.
        record_budget: Maximum context entry budget for the brief.

    Returns:
        Updated matches with stitched chunks and per-context valid hash sets.
    """
    delivered_hashes = dict(previously_delivered)
    suppression_hashes: dict[str, frozenset[str]] = {}
    unsuppressed_indices: list[int] = []
    stitch_inputs: list[ContextStitchCandidateInput] = []

    for index, match in enumerate(selected):
        neighbors = neighbors_by_chunk_id.get(match.chunk.id)
        prev_chunk = neighbors.prev_chunk if neighbors is not None else None
        next_chunk = neighbors.next_chunk if neighbors is not None else None
        valid_hashes = _valid_suppression_hashes(
            seed=match.chunk,
            prev_chunk=prev_chunk,
            next_chunk=next_chunk,
        )
        suppression_hashes[match.context.id] = valid_hashes
        previous_hash = delivered_hashes.get(match.context.id)
        if (
            previous_hash is not None
            and not previous_hash.startswith("partial:")
            and previous_hash in valid_hashes
        ):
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

    if not stitch_inputs or not any(
        item.prev_bytes is not None or item.next_bytes is not None
        for item in stitch_inputs
    ):
        return selected, suppression_hashes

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
    return updated, suppression_hashes


def _valid_suppression_hashes(
    *,
    seed: ContextChunkRecord,
    prev_chunk: ContextChunkRecord | None,
    next_chunk: ContextChunkRecord | None,
) -> frozenset[str]:
    """Return every full (non-partial) hash equivalent to one seed and its neighbors."""
    hashes = {seed.content_hash}
    if prev_chunk is not None:
        hashes.add(_composite_chunk_hash((prev_chunk, seed)))
    if next_chunk is not None:
        hashes.add(_composite_chunk_hash((seed, next_chunk)))
    if prev_chunk is not None and next_chunk is not None:
        hashes.add(_composite_chunk_hash((prev_chunk, seed, next_chunk)))
    return frozenset(hashes)


def _composite_chunk_hash(chunks: Sequence[ContextChunkRecord]) -> str:
    """Compute the deterministic composite hash across ordered stitched chunks."""
    if len(chunks) == 1:
        return chunks[0].content_hash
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
