"""Tests-only retrieval-kernel contract double for Python application integration."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from app.memory.domain.entities.context_read_models import ContextSearchMatch
from app.memory.domain.repositories.contexts.context_retrieval_kernel_provider import (
    ContextRetrievalFusionTrace,
    ContextRetrievalMergeTraceResult,
    ContextStitchCandidateInput,
    ContextStitchCandidatePlan,
    IContextRetrievalKernelProvider,
)

_HYBRID_CANDIDATE_MULTIPLIER = 6
_MAX_HYBRID_CANDIDATE_LIMIT = 50
_RECIPROCAL_RANK_FUSION_CONSTANT = 60
_VECTOR_RECIPROCAL_RANK_WEIGHT = 1.01
_FUSED_RETRIEVAL_REASON = (
    "Context ranked across lexical and semantic vector evidence "
    "using best-lane reciprocal-rank fusion."
)


@dataclass(slots=True)
class _FusionEvidence:
    representative: ContextSearchMatch
    representative_contribution: float
    fused_score: float
    first_seen: int
    fts_score: float | None = None
    vector_score: float | None = None


@dataclass(frozen=True, slots=True)
class TestContextRetrievalKernelProvider(IContextRetrievalKernelProvider):
    """Provide deterministic ranking semantics only inside Python application tests."""

    __test__ = False

    @property
    def authority(self) -> str:
        """Return the tests-only authority identifier.

        Returns:
            ``test`` so runtime provenance cannot confuse this double with Rust.
        """
        return "test"

    def hybrid_candidate_limit(self, limit: int) -> int:
        """Return the frozen test contract candidate bound.

        Args:
            limit: Requested final result count.

        Returns:
            Bounded per-lane candidate count.
        """
        return min(
            _MAX_HYBRID_CANDIDATE_LIMIT,
            max(limit, limit * _HYBRID_CANDIDATE_MULTIPLIER),
        )

    def merge(
        self,
        fts_matches: list[ContextSearchMatch],
        vector_matches: list[ContextSearchMatch],
        limit: int,
    ) -> list[ContextSearchMatch]:
        """Return the frozen integration-test Hybrid ranking contract.

        Args:
            fts_matches: Ordered lexical lane.
            vector_matches: Ordered vector lane.
            limit: Maximum returned matches.

        Returns:
            Deterministically fused Context matches.
        """
        evidence_by_context: dict[str, _FusionEvidence] = {}
        first_seen = 0
        for lane_name, lane_matches in (
            ("fts", fts_matches),
            ("vector", vector_matches),
        ):
            seen_context_ids: set[str] = set()
            for rank, match in enumerate(lane_matches, start=1):
                context_id = match.context.id
                if context_id in seen_context_ids:
                    continue
                seen_context_ids.add(context_id)
                contribution = 1.0 / (_RECIPROCAL_RANK_FUSION_CONSTANT + rank)
                if lane_name == "vector":
                    contribution *= _VECTOR_RECIPROCAL_RANK_WEIGHT
                evidence = evidence_by_context.get(context_id)
                if evidence is None:
                    evidence = _FusionEvidence(
                        representative=match,
                        representative_contribution=contribution,
                        fused_score=0.0,
                        first_seen=first_seen,
                    )
                    evidence_by_context[context_id] = evidence
                    first_seen += 1
                evidence.fused_score = max(evidence.fused_score, contribution)
                if contribution > evidence.representative_contribution:
                    evidence.representative = match
                    evidence.representative_contribution = contribution
                if lane_name == "fts":
                    evidence.fts_score = match.fts_score
                else:
                    evidence.vector_score = match.vector_score
        ranked = sorted(
            evidence_by_context.values(),
            key=lambda evidence: (-evidence.fused_score, evidence.first_seen),
        )[:limit]
        return [_fused_match(evidence) for evidence in ranked]

    def merge_with_trace(
        self,
        fts_matches: list[ContextSearchMatch],
        vector_matches: list[ContextSearchMatch],
        limit: int,
    ) -> ContextRetrievalMergeTraceResult:
        """Return tests-only fusion and deterministic diagnostic counters.

        Args:
            fts_matches: Ordered lexical lane.
            vector_matches: Ordered vector lane.
            limit: Maximum returned matches.

        Returns:
            Fused matches paired with tests-only trace counters.
        """
        matches = tuple(self.merge(fts_matches, vector_matches, limit))
        fts_ids = [match.context.id for match in fts_matches]
        vector_ids = [match.context.id for match in vector_matches]
        fts_unique = set(fts_ids)
        vector_unique = set(vector_ids)
        representative_fts = sum(1 for match in matches if match.fts_score is not None)
        trace = ContextRetrievalFusionTrace(
            fts_input_count=len(fts_ids),
            vector_input_count=len(vector_ids),
            fts_unique_count=len(fts_unique),
            vector_unique_count=len(vector_unique),
            fts_duplicate_count=len(fts_ids) - len(fts_unique),
            vector_duplicate_count=len(vector_ids) - len(vector_unique),
            fused_candidate_count=len(fts_unique | vector_unique),
            cross_lane_count=len(fts_unique & vector_unique),
            returned_count=len(matches),
            representative_fts_count=representative_fts,
            representative_vector_count=len(matches) - representative_fts,
        )
        return ContextRetrievalMergeTraceResult(matches=matches, trace=trace)

    def rank_best(
        self,
        matches: list[ContextSearchMatch],
        limit: int,
    ) -> list[ContextSearchMatch]:
        """Return the highest-scoring chunk per Context for integration tests.

        Args:
            matches: Candidate matches.
            limit: Maximum returned Context count.

        Returns:
            Best match per Context in score order.
        """
        best_by_context: dict[str, ContextSearchMatch] = {}
        for match in matches:
            existing = best_by_context.get(match.context.id)
            if existing is None or match.score > existing.score:
                best_by_context[match.context.id] = match
        return sorted(
            best_by_context.values(),
            key=lambda match: match.score,
            reverse=True,
        )[:limit]

    def plan_stitched_chunks(
        self,
        candidates: Sequence[ContextStitchCandidateInput],
        byte_budget: int,
        record_budget: int,
        max_chunks_per_context: int = 3,
        max_context_byte_share_pct: int = 40,
    ) -> tuple[ContextStitchCandidatePlan, ...]:
        """Mirror the Rust 2-pass sibling stitching planner for integration tests.

        Args:
            candidates: Ordered candidate byte measurements and heading continuity flags.
            byte_budget: Total UTF-8 byte budget for the rendered brief.
            record_budget: Maximum number of delivered contexts.
            max_chunks_per_context: Maximum chunks stitched per context.
            max_context_byte_share_pct: Maximum share of byte_budget one context may claim.

        Returns:
            Deterministic include flags for each candidate in input order.

        Raises:
            ValueError: When stitching cap arguments are outside valid bounds.
        """
        if max_chunks_per_context < 1:
            raise ValueError("max_chunks_per_context must be at least 1")
        if not 1 <= max_context_byte_share_pct <= 100:
            raise ValueError("max_context_byte_share_pct must be between 1 and 100")

        count = len(candidates)
        include_prev = [False] * count
        include_seed = [False] * count
        include_next = [False] * count
        if count == 0 or byte_budget <= 0 or record_budget <= 0:
            return tuple(
                ContextStitchCandidatePlan(
                    include_prev=False,
                    include_seed=False,
                    include_next=False,
                )
                for _ in range(count)
            )

        remaining_budget = byte_budget
        selected_indices: list[int] = []
        for idx, candidate in enumerate(candidates):
            if len(selected_indices) >= record_budget:
                break
            if candidate.seed_bytes <= remaining_budget:
                include_seed[idx] = True
                remaining_budget -= candidate.seed_bytes
                selected_indices.append(idx)
            elif not selected_indices and remaining_budget > 0:
                include_seed[idx] = True
                remaining_budget = 0
                selected_indices.append(idx)

        if remaining_budget > 0 and max_chunks_per_context > 1:
            share_cap = (byte_budget * max_context_byte_share_pct) // 100
            for idx in selected_indices:
                candidate = candidates[idx]
                per_context_cap = max(candidate.seed_bytes, share_cap)
                used_context_bytes = candidate.seed_bytes
                chunk_count = 1
                siblings: list[tuple[bool, bool, int]] = []
                if candidate.prev_bytes is not None:
                    siblings.append(
                        (candidate.prev_same_heading, False, candidate.prev_bytes)
                    )
                if candidate.next_bytes is not None:
                    siblings.append(
                        (candidate.next_same_heading, True, candidate.next_bytes)
                    )
                siblings.sort(key=lambda option: (option[0], option[1]), reverse=True)
                for _same_heading, is_next, sibling_bytes in siblings:
                    if (
                        chunk_count < max_chunks_per_context
                        and used_context_bytes + sibling_bytes <= per_context_cap
                        and sibling_bytes <= remaining_budget
                    ):
                        if is_next:
                            include_next[idx] = True
                        else:
                            include_prev[idx] = True
                        used_context_bytes += sibling_bytes
                        remaining_budget -= sibling_bytes
                        chunk_count += 1

        return tuple(
            ContextStitchCandidatePlan(
                include_prev=include_prev[idx],
                include_seed=include_seed[idx],
                include_next=include_next[idx],
            )
            for idx in range(count)
        )


def _fused_match(evidence: _FusionEvidence) -> ContextSearchMatch:
    representative = evidence.representative
    why_retrieved = representative.why_retrieved
    if evidence.fts_score is not None and evidence.vector_score is not None:
        why_retrieved = _FUSED_RETRIEVAL_REASON
    return ContextSearchMatch(
        context=representative.context,
        chunk=representative.chunk,
        score=evidence.fused_score,
        fts_score=evidence.fts_score,
        vector_score=evidence.vector_score,
        why_retrieved=why_retrieved,
    )


def create_test_context_retrieval_kernel_provider() -> IContextRetrievalKernelProvider:
    """Create the deterministic tests-only retrieval provider.

    Returns:
        Fresh tests-only retrieval-kernel provider instance.
    """
    return TestContextRetrievalKernelProvider()
