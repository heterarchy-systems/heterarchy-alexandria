"""Direct in-process service gateway for mounted FastAPI /mcp tool execution."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, NoReturn

from fastapi import status

from app.mcp_server.backend_api_client import AlexandriaApiError
from app.memory.application.contexts.records.context_search_service import (
    ContextSearchService,
)
from app.memory.application.retrieval.recall.recall_service import RecallService
from app.memory.domain.event_enum.context_enums import (
    ContextRecallLifecycleStatus,
    ContextScope,
    RagStrategy,
)
from app.memory.domain.event_enum.recall_enums import RecallScopeMode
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
from app.shared.exceptions.obsidian_exceptions import ObsidianDomainError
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


def _require_project_read(
    project: str,
    request: ContextBriefRequest | RecallRequestSchema,
) -> None:
    """Intersect the task with an operator-bound project, never a caller-supplied grant."""
    if (
        request.project != project
        or (
            request.include_scopes
            and ContextScope.PROJECT not in request.include_scopes
        )
        or request.workspace_id is not None
        or request.include_lifecycle_statuses
        or request.strategy == RagStrategy.AUTO
    ):
        raise AlexandriaApiError(403, "Outside the project read boundary")
    if isinstance(request, RecallRequestSchema):
        selector = request.exact_selector
        if (
            request.related_projects
            or (
                request.scope_mode == RecallScopeMode.STRICT
                and not request.include_scopes
            )
            or (
                selector is not None
                and selector.logical_identity is not None
                and selector.logical_identity.project != project
            )
        ):
            raise AlexandriaApiError(403, "Outside the project read boundary")


class InProcessMcpBackendGateway:
    """Direct container-backed MCP tool gateway avoiding ASGI HTTP loopback."""

    def __init__(
        self,
        container: ApplicationContainer,
        database: Database,
        read_project: str | None,
    ) -> None:
        """Initialize the in-process MCP gateway.

        Args:
            database: Lifecycle-owned PostgreSQL database coordinator.
        """
        self._container = container
        self._database = database
        self._read_project = read_project

    async def _verify_project_sources(
        self,
        project: str,
        context_ids: set[str],
    ) -> None:
        """Do not disclose any indexed evidence after removal or a scope change."""
        if not context_ids:
            return
        reader: ObsidianNoteReader = await resolve_provider(
            self._container.obsidian.note_reader
        )
        ids = tuple(context_id.removeprefix("obsidian:") for context_id in context_ids)
        notes = await reader.verified_indexed_sources(ids)
        if len(notes) != len(ids) or any(
            not note.is_shared_source(project) for note in notes.values()
        ):
            raise AlexandriaApiError(404, "Note unavailable")

    async def context_brief(self, request: ContextBriefRequest) -> JSONValue:
        """Build a budgeted context brief directly against ContextSearchService."""
        scopes = request.include_scopes
        if self._read_project is not None:
            _require_project_read(project=self._read_project, request=request)
            scopes = [ContextScope.PROJECT]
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
                    include_scopes=scopes,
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
                    report_period=request.report_period,
                    entity=request.entity,
                )
                if self._read_project is not None:
                    await self._verify_project_sources(
                        project=self._read_project,
                        context_ids={
                            entry["context_id"]
                            for entry in (
                                *brief["entries"],
                                *brief["already_delivered"],
                                *brief["omitted"],
                            )
                        },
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
        """Execute high-level recall directly against RecallService."""
        command = request.to_contract()
        if self._read_project is not None:
            _require_project_read(project=self._read_project, request=request)
            command = replace(
                command,
                scope_mode=RecallScopeMode.STRICT,
                include_scopes=(ContextScope.PROJECT,),
                include_lifecycle_statuses=ContextRecallLifecycleStatus.default_recall_values(),
            )
        async with self._database.request_session() as session:
            try:
                service: RecallService = await resolve_provider(
                    self._container.recall_service
                )
                result = await service.recall(command)
                if self._read_project is not None:
                    await self._verify_project_sources(
                        project=self._read_project,
                        context_ids={item.match.context.id for item in result.matches},
                    )
                return RecallResponseSchema.from_entity(result)
            except Exception as exc:
                _raise_mapped_api_error(exc, CONTEXT_ROUTE_EXCEPTION_MAPPING)
            finally:
                await session.rollback()

    async def read_note(
        self,
        *,
        note_id: str | None,
        path: str | None,
        raw: bool,
    ) -> JSONValue:
        """Read one Obsidian note in parsed or raw mode directly via ObsidianNoteReader.

        Args:
            path: Optional vault-relative Markdown path.

        Raises:
            ValueError: If neither ``note_id`` nor ``path`` is provided.
        """
        if self._read_project is not None and raw:
            raise AlexandriaApiError(
                403, "Raw sources are unavailable on this endpoint"
            )
        if self._read_project is not None and path is not None and note_id is not None:
            raise ValueError("Provide only one note_id or path")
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
                elif note_id is not None:
                    note = await service.read_note(note_id=note_id)
                else:
                    raise ValueError("note_id or path is required")
                if self._read_project is not None and not note.is_shared_source(
                    self._read_project
                ):
                    raise AlexandriaApiError(404, "Note unavailable")
                return schema_payload(ObsidianNoteResponse.from_entity(note))
            except Exception as exc:
                if self._read_project is not None and isinstance(
                    exc, ObsidianDomainError
                ):
                    raise AlexandriaApiError(404, "Note unavailable") from exc
                _raise_mapped_api_error(exc, OBSIDIAN_ROUTE_EXCEPTION_MAPPING)
            finally:
                await session.rollback()

    async def verified_upsert(
        self,
        request: ObsidianVerifiedUpsertRequestSchema,
    ) -> ObsidianVerifiedUpsertResponse:
        """Execute logical verified upsert directly with independent session ownership."""
        if self._read_project is not None:
            raise AlexandriaApiError(403, "This endpoint is read-only")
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
        """Execute typed relation mutation directly with independent session ownership."""
        if self._read_project is not None:
            raise AlexandriaApiError(403, "This endpoint is read-only")
        async with self._database.request_session():
            try:
                service: ObsidianRelateService = await resolve_provider(
                    self._container.obsidian.relate_service
                )
                result = await service.relate(request.to_command())
                return ObsidianRelateResponse.from_entity(result)
            except Exception as exc:
                _raise_mapped_api_error(exc, _RELATE_ROUTE_EXCEPTION_MAPPING)
