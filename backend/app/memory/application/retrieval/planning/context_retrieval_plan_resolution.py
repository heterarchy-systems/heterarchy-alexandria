"""Resolve a requested Context retrieval strategy into one fixed lane."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

from app.memory.domain.event_enum.context_enums import RagStrategy

_AUTO_CANDIDATE_MULTIPLIER: Final[int] = 6
_AUTO_MAX_CANDIDATE_BUDGET: Final[int] = 50
_AUTO_GRAPH_EXPANSION_DEPTH: Final[int] = 2


@dataclass(frozen=True, slots=True, kw_only=True)
class ContextRetrievalExecutionSelection:
    """Fixed lane plus AUTO-only budget and graph expansion settings."""

    strategy: RagStrategy
    hybrid_lane_budget: int | None
    graph_expansion_depth: int


def resolve_context_retrieval_execution(
    requested_strategy: RagStrategy,
    limit: int,
) -> ContextRetrievalExecutionSelection:
    """Resolve one request mode into a fixed lane without guessing query intent.

    AUTO always runs bounded Hybrid recall plus wikilink expansion; the caller
    model, not keyword heuristics, decides any narrower filters.

    Args:
        requested_strategy: Caller-requested fixed lane or AUTO mode.
        limit: Requested final result count.

    Returns:
        Execution selection consumed by the Context search orchestrator.
    """
    if requested_strategy is not RagStrategy.AUTO:
        return ContextRetrievalExecutionSelection(
            strategy=requested_strategy,
            hybrid_lane_budget=None,
            graph_expansion_depth=0,
        )
    return ContextRetrievalExecutionSelection(
        strategy=RagStrategy.HYBRID,
        hybrid_lane_budget=min(
            _AUTO_MAX_CANDIDATE_BUDGET, max(limit, limit * _AUTO_CANDIDATE_MULTIPLIER)
        ),
        graph_expansion_depth=_AUTO_GRAPH_EXPANSION_DEPTH,
    )


def bounded_hybrid_budgets(
    hybrid_lane_budget: int | None,
    native_candidate_limit: int,
    final_limit: int,
) -> tuple[int, int]:
    """Bound Hybrid lane budgets by the Rust candidate-limit authority.

    Args:
        hybrid_lane_budget: AUTO per-lane budget, or None for fixed requests.
        native_candidate_limit: Rust-authoritative maximum pre-fusion candidates.
        final_limit: Requested final top-k.

    Returns:
        FTS and vector candidate budgets.
    """
    if hybrid_lane_budget is None:
        return native_candidate_limit, native_candidate_limit
    budget = min(native_candidate_limit, max(final_limit, hybrid_lane_budget))
    return budget, budget
