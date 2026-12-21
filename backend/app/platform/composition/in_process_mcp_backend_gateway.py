"""Direct in-process service gateway for mounted FastAPI /mcp tool execution."""

from __future__ import annotations

from typing import TYPE_CHECKING, NoReturn

from fastapi import status

from app.mcp_server.backend_api_client import AlexandriaApiError
from app.memory.application.contexts.records.context_search_service import (
    ContextSearchService,
)
from app.memory.application.retrieval.recall.recall_service import RecallService
from app.memory.interface.schemas.context.context_brief_schema import (
    ContextBriefRequest,
    ContextBriefResponse,
)
from app.memory.interface.schemas.context.recall_request_schema import (
    RecallRequestSchema,
)
from app.memory.interface.schemas.context.recall_response_schema import (
    RecallResponseSchema,
)
from app.obsidian.application.notes.reading.obsidian_note_reader import (
    ObsidianNoteReader,
)
from app.obsidian.application.notes.relations.obsidian_relate_service import (
    ObsidianRelateService,
)
from app.obsidian.application.notes.verified_upsert.obsidian_verified_upsert_service import (
    ObsidianVerifiedUpsertService,
)
from app.obsidian.interface.schemas.obsidian.notes.obsidian_note_schema import (
    ObsidianNoteResponse,
)
from app.obsidian.interface.schemas.obsidian.notes.obsidian_source_schema import (
    ObsidianNoteRawReadResponse,
)
from app.obsidian.interface.schemas.obsidian.obsidian_relation_schema import (
    ObsidianRelateRequestSchema,
    ObsidianRelateResponse,
)
from app.obsidian.interface.schemas.obsidian.obsidian_verified_upsert_schema import (
    ObsidianVerifiedUpsertRequestSchema,
    ObsidianVerifiedUpsertResponse,
)
from app.platform.lifecycle.provider_resolution import resolve_provider
from app.shared.exceptions.exception_decorators import RouteExceptionStatusMapping
from app.shared.exceptions.obsidian_relation_exceptions import (
    ObsidianRelateInvalidRelationError,
    ObsidianRelateSelfEdgeError,
    ObsidianRelateTargetNotFoundError,
)
from app.shared.exceptions.route_exceptions import (
    CONTEXT_ROUTE_EXCEPTION_MAPPING,
    OBSIDIAN_ROUTE_EXCEPTION_MAPPING,
    OBSIDIAN_SAVE_ROUTE_EXCEPTION_MAPPING,
)
from app.shared.infrastructure.database import Database
from app.shared.serialization.model_codec import schema_payload
from app.shared.types.extra_types import JSONValue

if TYPE_CHECKING:
    from app.container import ApplicationContainer

_RELATE_ROUTE_EXCEPTION_MAPPING: RouteExceptionStatusMapping = {
    **OBSIDIAN_SAVE_ROUTE_EXCEPTION_MAPPING,
    ObsidianRelateTargetNotFoundError: status.HTTP_404_NOT_FOUND,
    ObsidianRelateInvalidRelationError: status.HTTP_422_UNPROCESSABLE_CONTENT,
    ObsidianRelateSelfEdgeError: status.HTTP_422_UNPROCESSABLE_CONTENT,
}


def _raise_mapped_api_error(
    exc: Exception,
    mapping: RouteExceptionStatusMapping,
) -> NoReturn:
    """Translate a domain exception using route status mappings into AlexandriaApiError.

    Args:
        exc: Raised domain or boundary exception.
        mapping: Route exception status mapping for the active operation.

    Raises:
        AlexandriaApiError: When ``exc`` matches an entry in ``mapping``.
        Exception: Re-raises ``exc`` unchanged when unmapped.
    """
    for exception_type, target in mapping.items():
        if isinstance(exc, exception_type):
            if isinstance(target, tuple):
                status_code, detail = target
            else:
                status_code = target
                detail = str(exc) or exception_type.__name__
            raise AlexandriaApiError(status_code, detail) from exc
    raise exc


class InProcessMcpBackendGateway:
    """Direct container-backed MCP tool gateway avoiding ASGI HTTP loopback."""

    def __init__(
        self,
        container: ApplicationContainer,
        database: Database,
    ) -> None:
        """Initialize the in-process MCP gateway.

        Args:
            container: Root application dependency container.
            database: Lifecycle-owned PostgreSQL database coordinator.
        """
        self._container = container
        self._database = database

    async def context_brief(self, request: ContextBriefRequest) -> JSONValue:
        """Build a budgeted context brief directly against ContextSearchService.

        Args:
            request: Validated Context brief boundary contract.

        Returns:
            Serialized ContextBriefResponse JSON payload.
        """
        async with self._database.request_session() as session:
            try:
                service: ContextSearchService = await resolve_provider(
                    self._container.memory.context_search_service
                )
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
                    include_daily_compacts=request.include_daily_compacts,
                    created_after=request.created_after,
                    created_before=request.created_before,
                )
                return schema_payload(ContextBriefResponse.model_validate(brief))
            except Exception as exc:
                _raise_mapped_api_error(exc, CONTEXT_ROUTE_EXCEPTION_MAPPING)
            finally:
                await session.rollback()

    async def recall(
        self,
        request: RecallRequestSchema,
    ) -> RecallResponseSchema:
        """Execute high-level recall directly against RecallService.

        Args:
            request: Validated high-level recall request contract.

        Returns:
            Typed RecallResponseSchema response.
        """
        async with self._database.request_session() as session:
            try:
                service: RecallService = await resolve_provider(
                    self._container.recall_service
                )
                result = await service.recall(request.to_contract())
                return RecallResponseSchema.from_entity(result)
            except Exception as exc:
                _raise_mapped_api_error(exc, CONTEXT_ROUTE_EXCEPTION_MAPPING)
            finally:
                await session.rollback()

    async def read_note(
        self,
        *,
        note_id: str | None = None,
        path: str | None = None,
        raw: bool = False,
    ) -> JSONValue:
        """Read one Obsidian note in parsed or raw mode directly via ObsidianNoteReader.

        Args:
            note_id: Optional stable note identifier.
            path: Optional vault-relative Markdown path.
            raw: Whether to read exact raw source bytes and diagnostics.

        Returns:
            Serialized ObsidianNoteResponse or ObsidianNoteRawReadResponse payload.

        Raises:
            ValueError: If neither ``note_id`` nor ``path`` is provided.
        """
        if path is None and note_id is None:
            raise ValueError("note_id or path is required")
        async with self._database.request_session() as session:
            try:
                service: ObsidianNoteReader = await resolve_provider(
                    self._container.obsidian.note_reader
                )
                if raw:
                    raw_read = await service.read_note_raw(
                        path=path,
                        note_id=note_id,
                    )
                    return schema_payload(
                        ObsidianNoteRawReadResponse.from_entity(raw_read)
                    )
                if path is not None:
                    note = await service.read_note_by_path(relative_path=path)
                    return schema_payload(ObsidianNoteResponse.from_entity(note))
                if note_id is None:
                    raise ValueError("note_id or path is required")
                note = await service.read_note(note_id=note_id)
                return schema_payload(ObsidianNoteResponse.from_entity(note))
            except Exception as exc:
                _raise_mapped_api_error(exc, OBSIDIAN_ROUTE_EXCEPTION_MAPPING)
            finally:
                await session.rollback()

    async def verified_upsert(
        self,
        request: ObsidianVerifiedUpsertRequestSchema,
    ) -> ObsidianVerifiedUpsertResponse:
        """Execute logical verified upsert directly with independent session ownership.

        Args:
            request: Validated logical verified-upsert request contract.

        Returns:
            Typed ObsidianVerifiedUpsertResponse receipt.
        """
        async with self._database.request_session():
            try:
                service: ObsidianVerifiedUpsertService = await resolve_provider(
                    self._container.obsidian.verified_upsert_service
                )
                result = await service.upsert(request.to_command())
                return ObsidianVerifiedUpsertResponse.from_entity(result)
            except Exception as exc:
                _raise_mapped_api_error(exc, OBSIDIAN_SAVE_ROUTE_EXCEPTION_MAPPING)

    async def relate(
        self,
        request: ObsidianRelateRequestSchema,
    ) -> ObsidianRelateResponse:
        """Execute typed relation mutation directly with independent session ownership.

        Args:
            request: Validated relation mutation request contract.

        Returns:
            Typed ObsidianRelateResponse payload.
        """
        async with self._database.request_session():
            try:
                service: ObsidianRelateService = await resolve_provider(
                    self._container.obsidian.relate_service
                )
                result = await service.relate(request.to_command())
                return ObsidianRelateResponse.from_entity(result)
            except Exception as exc:
                _raise_mapped_api_error(exc, _RELATE_ROUTE_EXCEPTION_MAPPING)
