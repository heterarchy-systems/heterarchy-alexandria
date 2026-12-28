"""Behavior tests for retrieval primitives."""

from __future__ import annotations

from app.memory.application.retrieval.planning.context_query_planning import (
    context_query_variants,
)


def test_context_query_variants_include_focused_korean_topic_terms() -> None:
    """Natural Korean questions should retain a focused lexical fallback."""
    variants = context_query_variants("검색 품질 개선을 위해서 뭐가 있을까요?")

    assert variants[0] == "검색 품질 개선을 위해서 뭐가 있을까요?"
    assert "검색 품질" in variants
    assert len(variants) <= 16
