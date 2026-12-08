"""Typer commands for Memory Steward readiness and compact freshness workflows."""

from __future__ import annotations

import typer

from app.cli import maintenance_command_context
from app.cli.mcp_server_commands import _mcp_smoke_tools
from app.cli.output import run_json_command
from app.cli.type_validate.command_options import (
    DEFAULT_REQUIRED_MCP_TOOLS,
    ApplyOption,
    CoveredToOption,
    ForceOption,
    ForceRefreshOption,
    MaxCompactAgeDaysOption,
    MemoryCompactRefreshOptions,
    MemoryStewardReadinessOptions,
    ProjectOption,
    RefreshCompactOption,
    SummaryOption,
)
from app.cli.type_validate.maintenance_payload_schemas import MaintenanceCheckPayload
from app.cli.type_validate.maintenance_payload_views import (
    check_ok,
    check_summary,
    preflight_ready,
)
from app.platform.config.mcp_config import McpApiConfig
from app.shared.types.extra_types import JSONValue


def register_memory_steward_commands(app: typer.Typer) -> None:
    """Register Memory Steward readiness commands on the parent Typer app.

    Args:
        app: Parent Memory Steward Typer app.
    """
    app.command("readiness")(_readiness)
    app.command("refresh-current-compact")(_refresh_current_compact)
    app.command("preflight")(_preflight)
    app.command("check")(_check)


def _readiness(
    project: ProjectOption = None,
    max_compact_age_days: MaxCompactAgeDaysOption = 30,
) -> int:
    """Check Memory Steward readiness."""
    options = MemoryStewardReadinessOptions(
        project=project,
        max_compact_age_days=max_compact_age_days,
    )

    async def operation() -> JSONValue:
        gateway = maintenance_command_context.build_compact_gateway()
        return await gateway.readiness(
            project=options.project,
            max_compact_age_days=options.max_compact_age_days,
        )

    exit_code = run_json_command(operation, error_prefix="Alexandria API error")
    return exit_code


def _refresh_current_compact(
    project: ProjectOption = None,
    max_compact_age_days: MaxCompactAgeDaysOption = 30,
    apply: ApplyOption = False,
    force: ForceOption = False,
    covered_to: CoveredToOption = None,
) -> int:
    """Plan or apply a CURRENT Memory Compact refresh.

    Args:
        force: Whether to force the operation instead of using current state.
    """
    options = MemoryCompactRefreshOptions(
        project=project,
        max_compact_age_days=max_compact_age_days,
        apply=apply,
        force=force,
        covered_to=covered_to,
    )

    async def operation() -> JSONValue:
        gateway = maintenance_command_context.build_compact_gateway()
        return await gateway.refresh_current(
            project=options.project,
            max_compact_age_days=options.max_compact_age_days,
            apply=options.apply,
            force=options.force,
            covered_to=options.covered_to,
        )

    exit_code = run_json_command(operation, error_prefix="Alexandria API error")
    return exit_code


def _preflight(
    project: ProjectOption = None,
    max_compact_age_days: MaxCompactAgeDaysOption = 30,
    refresh_compact: RefreshCompactOption = False,
    force_refresh: ForceRefreshOption = False,
    covered_to: CoveredToOption = None,
) -> int:
    """Check Memory Steward readiness and fail non-zero when attention is needed."""
    options = MemoryCompactRefreshOptions(
        project=project,
        max_compact_age_days=max_compact_age_days,
        apply=refresh_compact,
        force=force_refresh,
        covered_to=covered_to,
    )

    async def operation() -> JSONValue:
        gateway = maintenance_command_context.build_compact_gateway()
        return await gateway.refresh_current(
            project=options.project,
            max_compact_age_days=options.max_compact_age_days,
            apply=options.apply,
            force=options.force,
            covered_to=options.covered_to,
        )

    exit_code = run_json_command(
        operation,
        error_prefix="Alexandria API error",
        attention_required=lambda payload: not preflight_ready(payload),
    )
    return exit_code


def _check(
    project: ProjectOption = None,
    max_compact_age_days: MaxCompactAgeDaysOption = 30,
    refresh_compact: RefreshCompactOption = False,
    force_refresh: ForceRefreshOption = False,
    covered_to: CoveredToOption = None,
    summary: SummaryOption = False,
) -> int:
    """Run MCP tool smoke and Memory Steward preflight as one JSON check."""
    options = MemoryCompactRefreshOptions(
        project=project,
        max_compact_age_days=max_compact_age_days,
        apply=refresh_compact,
        force=force_refresh,
        covered_to=covered_to,
    )

    async def operation() -> JSONValue:
        mcp_smoke = await _mcp_smoke_tools(
            settings=McpApiConfig.from_env(),
            mcp_url=None,
            required_tools=DEFAULT_REQUIRED_MCP_TOOLS,
        )
        gateway = maintenance_command_context.build_compact_gateway()
        preflight_payload = await gateway.refresh_current(
            project=options.project,
            max_compact_age_days=options.max_compact_age_days,
            apply=options.apply,
            force=options.force,
            covered_to=options.covered_to,
        )
        if summary:
            return check_summary(mcp_smoke, preflight_payload)
        check_payload = MaintenanceCheckPayload(
            ok=check_ok(check_summary(mcp_smoke, preflight_payload)),
            mcp_smoke=mcp_smoke,
            preflight=preflight_payload,
        )
        return check_payload.model_dump(mode="json")

    exit_code = run_json_command(
        operation,
        error_prefix="Alexandria API error",
        attention_required=lambda payload: not check_ok(payload),
    )
    return exit_code


memory_steward_app = typer.Typer(
    help="Operate Memory Steward readiness and compaction workflows.",
    no_args_is_help=True,
    add_completion=False,
)
register_memory_steward_commands(memory_steward_app)
