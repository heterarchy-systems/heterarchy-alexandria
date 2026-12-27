"""PostgreSQL embedding vector storage type contracts."""

from __future__ import annotations

import pytest

from app.shared.types.embedding_types import normalize_embedding_vector


def test_embedding_vector_validation_rejects_non_finite_or_wrong_dimensions() -> None:
    """Invalid vectors should fail before reaching the PostgreSQL driver."""
    with pytest.raises(ValueError, match="non-finite"):
        normalize_embedding_vector((0.0, float("nan")), expected_dimensions=None)
    with pytest.raises(ValueError, match="unexpected dimensions"):
        normalize_embedding_vector((0.0,), expected_dimensions=2)
