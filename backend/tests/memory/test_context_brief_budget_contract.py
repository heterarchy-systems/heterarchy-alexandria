"""Budget-contract tests for the delivery brief builder."""

from __future__ import annotations

import pytest
from tests.memory.noop_collaborators import make_context_match

from app.memory.application.retrieval.context_brief import (
    MAX_CONTEXT_BRIEF_TOTAL_SERIALIZATION_BYTES,
    build_context_brief,
)
from app.shared.exceptions.memory_context_exceptions import (
    MemoryContextBriefBudgetError,
)


def test_tiny_budget_that_cannot_deliver_any_entry_raises_typed_error() -> None:
    """A budget too small for one entry must fail typed, not return empty."""
    match = make_context_match(
        "ctx-tiny", score=1.0, content="## Goal\nShip the brief.\n", chunk_index=1
    )

    with pytest.raises(MemoryContextBriefBudgetError) as excinfo:
        build_context_brief(
            query="tiny",
            matches=[match],
            byte_budget=32,
        )

    assert "byte_budget=32" in str(excinfo.value)


def test_absent_matches_stay_a_legitimate_empty_delivery() -> None:
    """No matches means nothing to deliver: the empty brief stays a success."""
    payload = build_context_brief(query="empty", matches=[], byte_budget=32)

    assert payload["entries"] == []
    assert payload["omitted"] == []


def test_total_serialization_payload_cap_is_enforced() -> None:
    """A payload whose omission metadata exceeds the total cap fails typed."""
    section_count = 2400
    content = "\n".join(
        f"## Section {index}\nbody {index}\n" for index in range(section_count)
    )
    match = make_context_match("ctx-huge", score=1.0, content=content, chunk_index=1)

    with pytest.raises(MemoryContextBriefBudgetError) as excinfo:
        build_context_brief(
            query="cap",
            matches=[match],
            byte_budget=2_000,
            record_budget=1,
        )

    assert f"{MAX_CONTEXT_BRIEF_TOTAL_SERIALIZATION_BYTES} bytes" in str(excinfo.value)
