"""Backend-independent vector relevance scoring."""

from __future__ import annotations

# shortcut: calibrated for automatic multilingual-e5-small briefs. Cross-language
# candidates may rank correctly below this floor. Recalibrate on model changes.
MIN_VECTOR_EVIDENCE_SCORE = 0.93
MAX_VECTOR_EVIDENCE_DISTANCE = 2.0 * (1.0 - MIN_VECTOR_EVIDENCE_SCORE)


def cosine_distance_to_score(distance: float) -> float:
    """Convert cosine distance into a bounded similarity score.

    Returns:
        Similarity score bounded to the inclusive range from zero to one.
    """
    bounded_distance = min(max(distance, 0.0), 2.0)
    return 1.0 - (bounded_distance / 2.0)
