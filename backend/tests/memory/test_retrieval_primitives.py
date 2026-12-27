"""Behavior tests for retrieval primitives."""

from __future__ import annotations

from datetime import UTC, datetime

from tests.memory.context_embedding_test_providers import FakeEmbeddingProvider

from app.memory.application.retrieval.embeddings.embedding_document import (
    EMBEDDING_DOCUMENT_INPUT_FORMAT,
    build_embedding_document_text,
)
from app.memory.application.retrieval.planning.context_query_planning import (
    context_query_variants,
)

NOW = datetime(2026, 7, 27, tzinfo=UTC)


def test_embedding_document_text_includes_title_and_heading() -> None:
    """Document vectors should encode structural metadata with chunk content."""
    text = build_embedding_document_text(
        content="검색 품질은 rank fusion으로 평가한다.",
        title="Alexandria 검색",
        heading="Hybrid ranking",
    )

    assert text == (
        "Title: Alexandria 검색\n"
        "Heading: Hybrid ranking\n\n"
        "검색 품질은 rank fusion으로 평가한다."
    )
    fingerprint = FakeEmbeddingProvider().fingerprint()
    assert fingerprint.document_input_format == EMBEDDING_DOCUMENT_INPUT_FORMAT
    assert (
        fingerprint.identity_payload()["document_input_format"]
        == EMBEDDING_DOCUMENT_INPUT_FORMAT
    )


def test_context_query_variants_include_focused_korean_topic_terms() -> None:
    """Natural Korean questions should retain a focused lexical fallback."""
    variants = context_query_variants("검색 품질 개선을 위해서 뭐가 있을까요?")

    assert variants[0] == "검색 품질 개선을 위해서 뭐가 있을까요?"
    assert "검색 품질" in variants
    assert len(variants) <= 16
