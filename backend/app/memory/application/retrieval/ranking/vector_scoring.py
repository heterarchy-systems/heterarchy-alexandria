"""Backend-independent vector relevance scoring."""

from __future__ import annotations

# shortcut: calibrated 2026-12-21 for intfloat/multilingual-e5-small, where unrelated
# nearest neighbours score 0.91-0.928 and relevant ones >= 0.93; recalibrate if the
# embedding model changes. Weaker vector-only hits are noise, so recall can say "none".
MIN_VECTOR_EVIDENCE_SCORE = 0.93
MAX_VECTOR_EVIDENCE_DISTANCE = 2.0 * (1.0 - MIN_VECTOR_EVIDENCE_SCORE)


def cosine_distance_to_score(distance: float) -> float:
    """Convert cosine distance into a bounded similarity score.

    Args:
        distance: Cosine distance value to normalize.

    Returns:
        Similarity score bounded to the inclusive range from zero to one.
    """
    bounded_distance = min(max(distance, 0.0), 2.0)
    return 1.0 - (bounded_distance / 2.0)
