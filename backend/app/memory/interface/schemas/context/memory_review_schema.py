"""Operator-only queries over shared project memory."""

from typing import Annotated

from pydantic import Field, StringConstraints

from app.memory.domain.event_enum.context_enums import MemoryReviewReason
from app.shared.schemas.common_schemas import StrictSchemaModel

type _Name = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)
]


class MemoryReviewQuery(StrictSchemaModel):
    """Read one project page, continuing with the last examined ID."""

    project: _Name
    after: _Name | None = None
    limit: int = Field(default=50, ge=1, le=100, strict=False)


class MemoryReviewItem(StrictSchemaModel):
    """One authorized note requiring review, without its contents."""

    note_id: str
    reasons: tuple[MemoryReviewReason, ...]
    duplicate_of: str | None


class MemoryReviewResponse(StrictSchemaModel):
    """Only findings are returned. The cursor covers every examined record."""

    examined: int
    next_after: str | None
    items: tuple[MemoryReviewItem, ...]


class ProcedureReviewQuery(StrictSchemaModel):
    """Bind the eligibility check to the exact candidate bytes."""

    project: _Name
    note_id: _Name
    expected_source_hash: Annotated[str, StringConstraints(pattern="^[0-9a-f]{64}$")]


class ProcedureReviewResponse(StrictSchemaModel):
    """Evidence readiness confers no authority to activate a skill."""

    ready_for_owner_review: bool
    reasons: tuple[str, ...]
    independent_runs: int
    factual_sources: int
