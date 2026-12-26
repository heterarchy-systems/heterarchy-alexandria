"""Read-only diagnostics for operators. These routes are never mounted as MCP tools."""

from typing import Annotated

from dependency_injector.wiring import Provide, inject
from fastapi import APIRouter, Depends, Query

from app.container import ApplicationContainer
from app.memory.application.contexts.records.procedure_review import review_procedure
from app.memory.application.contexts.records.project_memory_review import (
    ProjectMemoryReview,
)
from app.memory.interface.schemas.context.memory_review_schema import (
    MemoryReviewItem,
    MemoryReviewQuery,
    MemoryReviewResponse,
    ProcedureReviewQuery,
    ProcedureReviewResponse,
)
from app.obsidian.application.notes.reading.obsidian_note_reader import (
    ObsidianNoteReader,
)
from app.shared.exceptions.exception_decorators import router_exception_status
from app.shared.exceptions.route_exceptions import CONTEXT_ROUTE_EXCEPTION_MAPPING

router = APIRouter(prefix="/memory/contexts", tags=["library-contexts"])


@router.get("/procedure-review", response_model=ProcedureReviewResponse)
@inject
async def review_procedure_candidate(
    query: Annotated[ProcedureReviewQuery, Query()],
    reader: Annotated[
        ObsidianNoteReader, Depends(Provide[ApplicationContainer.memory.note_reader])
    ],
) -> ProcedureReviewResponse:
    """Check the original evidence of a candidate without publishing or running it."""
    result = await review_procedure(
        reader=reader,
        project=query.project,
        note_id=query.note_id,
        expected_source_hash=query.expected_source_hash,
    )
    return ProcedureReviewResponse.model_validate(result, from_attributes=True)


@router.get("/review", response_model=MemoryReviewResponse)
@router_exception_status(CONTEXT_ROUTE_EXCEPTION_MAPPING)
@inject
async def review_project_memory(
    query: Annotated[MemoryReviewQuery, Query()],
    service: Annotated[
        ProjectMemoryReview,
        Depends(Provide[ApplicationContainer.memory.project_memory_review]),
    ],
) -> MemoryReviewResponse:
    """Find expired, replaced, duplicate and procedural notes in a shared project."""
    count, after, items = await service.inspect(
        project=query.project, after=query.after, limit=query.limit
    )
    return MemoryReviewResponse(
        examined=count,
        next_after=after,
        items=tuple(
            MemoryReviewItem.model_validate(item, from_attributes=True)
            for item in items
        ),
    )
