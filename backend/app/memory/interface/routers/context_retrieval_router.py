"""Routes for Context Vault retrieval and embedding operations."""

from typing import Annotated

from dependency_injector.wiring import Provide, inject
from fastapi import APIRouter, Depends, Response, status

from app.container import ApplicationContainer
from app.memory.application.contexts.records.context_search_service import (
    ContextSearchService,
)
from app.memory.interface.schemas.context.context_brief_schema import (
    ContextBriefRequest,
    ContextBriefResponse,
)
from app.memory.interface.schemas.context.context_index_schema import (
    RagStatusResponse,
)
from app.memory.interface.schemas.context.context_mapping import (
    health_payload,
    pack_payload,
)
from app.memory.interface.schemas.context.context_search_schema import (
    ContextPackResponse,
    ContextSearchRequest,
)
from app.platform.composition.memory import ContextRetrievalRuntime
from app.shared.exceptions.exception_decorators import router_exception_status
from app.shared.exceptions.route_exceptions import CONTEXT_ROUTE_EXCEPTION_MAPPING
from app.shared.type_validation.strict_json_body import model_validate_json_body

router = APIRouter(prefix="/memory/contexts", tags=["library-contexts"])


@router.post(
    "/retrieval/search",
    response_model=ContextPackResponse,
    status_code=status.HTTP_200_OK,
    description="Search Context Vault and return a Context Pack.",
    summary="Search contexts",
)
@router_exception_status(CONTEXT_ROUTE_EXCEPTION_MAPPING)
@inject
async def search_contexts(
    request: Annotated[
        ContextSearchRequest, Depends(model_validate_json_body(ContextSearchRequest))
    ],
    service: Annotated[
        ContextSearchService,
        Depends(Provide[ApplicationContainer.memory.context_search_service]),
    ],
) -> ContextPackResponse:
    """Search contexts for RAG.

    Args:
        request: Context search request.
        service: Context application service.

    Returns:
        Context Pack response.
    """
    pack = await service.search(
        query=request.query,
        strategy=request.strategy,
        limit=request.limit,
        project=request.project,
        kind=request.kind,
        include_scopes=request.include_scopes,
        workspace_id=request.workspace_id,
        agent_id=request.agent_id,
        user_id=request.user_id,
        session_id=request.session_id,
        include_lifecycle_statuses=request.include_lifecycle_statuses,
        prefer_memory_functions=request.prefer_memory_functions,
    )
    response = ContextPackResponse.model_validate(pack_payload(pack))
    return response


@router.post(
    "/retrieval/brief",
    response_model=ContextBriefResponse,
    status_code=status.HTTP_200_OK,
    description=(
        "Run the Context search path and derive a budgeted model-delivery "
        "brief with repetition suppression."
    ),
    summary="Build a budgeted context brief",
)
@router_exception_status(CONTEXT_ROUTE_EXCEPTION_MAPPING)
@inject
async def build_context_brief_route(
    request: Annotated[
        ContextBriefRequest, Depends(model_validate_json_body(ContextBriefRequest))
    ],
    service: Annotated[
        ContextSearchService,
        Depends(Provide[ApplicationContainer.memory.context_search_service]),
    ],
) -> ContextBriefResponse:
    """Build one budgeted, identity-free context brief.

    Args:
        request: Brief request with budgets, repetition state, and search
            filters.
        service: Context application service.

    Returns:
        Budgeted brief payload with exact byte accounting.
    """
    brief = await service.context_brief(
        query=request.query,
        strategy=request.strategy,
        limit=request.limit,
        project=request.project,
        kind=request.kind,
        include_scopes=request.include_scopes,
        workspace_id=request.workspace_id,
        agent_id=request.agent_id,
        user_id=request.user_id,
        session_id=request.session_id,
        include_lifecycle_statuses=request.include_lifecycle_statuses,
        prefer_memory_functions=request.prefer_memory_functions,
        byte_budget=request.byte_budget,
        record_budget=request.record_budget,
        previously_delivered=tuple(request.previously_delivered),
    )
    return ContextBriefResponse.model_validate(brief)


@router.get(
    "/rag/status",
    response_model=RagStatusResponse,
    status_code=status.HTTP_200_OK,
    description="Return Context RAG dependency health.",
    summary="Get context RAG status",
)
@router_exception_status(CONTEXT_ROUTE_EXCEPTION_MAPPING)
@inject
async def rag_status(
    http_response: Response,
    runtime: Annotated[
        ContextRetrievalRuntime,
        Depends(Provide[ApplicationContainer.memory.context_retrieval_runtime]),
    ],
) -> RagStatusResponse:
    """Return RAG dependency status.

    Args:
        http_response: Mutable HTTP response used for runtime provenance metadata.
        runtime: Shared Context retrieval and maintenance runtime.

    Returns:
        RAG health response.
    """
    health = await runtime.maintenance.rag_health_with_index_status()
    http_response.headers["X-Alexandria-Retrieval-Kernel-Authority"] = (
        runtime.search.retrieval_kernel_authority
    )
    response = RagStatusResponse.model_validate(health_payload(health))
    return response
