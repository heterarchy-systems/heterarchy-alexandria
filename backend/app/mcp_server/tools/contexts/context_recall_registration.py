"""Register Context search, brief, and recall MCP tools."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from mcp.server import MCPServer

from app.mcp_server.tools.backend_gateway_policy import (
    DEFAULT_CONTEXT_SEARCH_LIMIT,
    DEFAULT_CONTEXT_SEARCH_STRATEGY,
    bounded_search_limit,
)
from app.mcp_server.tools.mcp_backend_gateway import McpBackendGateway
from app.mcp_server.tools.tool_errors import backend_errors_for_client
from app.memory.domain.event_enum.context_enums import (
    ContextKind,
    ContextRecallLifecycleStatus,
    ContextScope,
    MemoryFunction,
    RagStrategy,
)
from app.memory.domain.types.context_payload_types import (
    MAX_CONTEXT_BRIEF_BYTES,
    MAX_CONTEXTS_PER_BRIEF,
)
from app.memory.interface.schemas.context.context_brief_schema import (
    ContextBriefRequest,
)
from app.memory.interface.schemas.context.context_search_schema import RecallEntity
from app.shared.types.extra_types import JSONValue


def register_context_brief_tool(
    server: MCPServer,
    gateway: McpBackendGateway,
) -> None:
    """Register the budgeted Context brief MCP tool.

    Args:
        server: MCPServer server receiving tool registrations.
        gateway: Backend tool gateway used by tool callbacks.
    """

    @server.tool(name="alexandria_context_brief")
    async def _tool_context_brief(
        query: str,
        byte_budget: int = MAX_CONTEXT_BRIEF_BYTES,
        record_budget: int = MAX_CONTEXTS_PER_BRIEF,
        previously_delivered: Sequence[Sequence[str]] | None = None,
        limit: int = DEFAULT_CONTEXT_SEARCH_LIMIT,
        strategy: RagStrategy = DEFAULT_CONTEXT_SEARCH_STRATEGY,
        project: str | None = None,
        kind: ContextKind | None = None,
        include_scopes: list[ContextScope] | None = None,
        workspace_id: str | None = None,
        agent_id: str | None = None,
        user_id: str | None = None,
        session_id: str | None = None,
        include_lifecycle_statuses: list[ContextRecallLifecycleStatus] | None = None,
        prefer_memory_functions: list[MemoryFunction] | None = None,
        include_daily_compacts: bool = False,
        report_period: str | None = None,
        entity: RecallEntity | None = None,
        created_after: datetime | None = None,
        created_before: datetime | None = None,
    ) -> JSONValue:
        """Read a bounded brief. Omitted project and scopes search all projects and GLOBAL.
        report_period matches YYYY-MM-DD or YYYY-MM-Wnn. AUTO adds links.

        Args:
            query: Search query.
            byte_budget: Maximum rendered utf-8 byte count.
            record_budget: Maximum number of delivered context entries.
            previously_delivered: Ordered ``(context_id, content_hash)`` pairs
                delivered to the same consumer by earlier briefs.
            limit: Maximum number of matching contexts retrieved.
            strategy: Retrieval strategy.
            project: Optional project filter; omit it with ``include_scopes``
                to search global notes and every project.
            kind: Optional context kind filter.
            include_scopes: Optional recall scopes.
            workspace_id: Optional workspace filter.
            agent_id: Optional agent filter.
            user_id: Optional user filter.
            session_id: Optional session filter.
            include_lifecycle_statuses: Optional administrative lifecycle filter.
            prefer_memory_functions: Optional soft functional-memory preference.
            include_daily_compacts: Include daily Memory Compact summaries; off
                by default because they match almost any query.
            created_after: Only notes created at or after this ISO-8601 instant
                with timezone. Resolve relative dates ("last week") yourself.
            created_before: Only notes created before this ISO-8601 instant.
            report_period: Exact frontmatter date or publisher week.
            entity: Exact trimmed frontmatter entity selector.

        Returns:
            Backend budgeted brief response payload.
        """
        pairs = [
            (pair[0], pair[1])
            for pair in (previously_delivered or ())
            if len(pair) == 2
        ]
        with backend_errors_for_client():
            return await gateway.context_brief(
                ContextBriefRequest(
                    query=query,
                    byte_budget=byte_budget,
                    record_budget=record_budget,
                    previously_delivered=pairs,
                    limit=bounded_search_limit(limit),
                    strategy=strategy,
                    project=project,
                    kind=kind,
                    include_scopes=[] if include_scopes is None else include_scopes,
                    workspace_id=workspace_id,
                    agent_id=agent_id,
                    user_id=user_id,
                    session_id=session_id,
                    include_lifecycle_statuses=(
                        []
                        if include_lifecycle_statuses is None
                        else include_lifecycle_statuses
                    ),
                    prefer_memory_functions=(
                        []
                        if prefer_memory_functions is None
                        else prefer_memory_functions
                    ),
                    include_daily_compacts=include_daily_compacts,
                    created_after=created_after,
                    created_before=created_before,
                    report_period=report_period,
                    entity=entity,
                ),
            )
