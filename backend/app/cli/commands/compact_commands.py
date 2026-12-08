"""Typer commands for Memory Steward readiness, coverage, and compact lifecycles."""

from __future__ import annotations

from typing import Annotated

import typer

from app.cli import maintenance_command_context
from app.cli.gateways.compact_http_gateway import (
    CompactDraftHttpGateway,
    CompactHttpGateway,
)
from app.cli.input_payload_reader import InputPayloadReader
from app.cli.output import run_json_command
from app.cli.type_validate.command_option_enums import StewardReadinessMode
from app.cli.type_validate.command_options import (
    ApplyOption,
    CoveredToOption,
    ForceOption,
    MaxCompactAgeDaysOption,
    ProjectOption,
)
from app.memory.domain.event_enum.memory_compact_enums import MemoryCompactStatus
from app.shared.types.extra_types import JSONValue


class CompactStewardCommands:
    """Typer command handlers for compact readiness, coverage, refresh, and reads."""

    @staticmethod
    def readiness(
        mode: Annotated[
            StewardReadinessMode,
            typer.Option(
                "--mode",
                case_sensitive=True,
                help="Steward inspection mode (compact, diagnose, or seal).",
            ),
        ] = StewardReadinessMode.COMPACT,
        project: ProjectOption = None,
        max_compact_age_days: MaxCompactAgeDaysOption = 30,
    ) -> int:
        """Inspect Memory Steward compact readiness, full diagnostics, or seal verdict.

        Args:
            mode: Steward inspection mode.
            project: Optional project scope filter for compact mode.
            max_compact_age_days: Maximum acceptable age for CURRENT compact freshness.

        Returns:
            Process-style exit code.
        """

        async def operation() -> JSONValue:
            gateway = CompactHttpGateway(maintenance_command_context.build_api_client())
            return await gateway.readiness(
                mode=mode,
                project=project,
                max_compact_age_days=max_compact_age_days,
            )

        return run_json_command(operation, error_prefix="Alexandria API error")

    @staticmethod
    def coverage(
        project: Annotated[
            str,
            typer.Option("--project", help="Project identity to evaluate."),
        ],
        start_date: Annotated[
            str,
            typer.Option("--start-date", help="Inclusive ISO start date (YYYY-MM-DD)."),
        ],
        end_date: Annotated[
            str,
            typer.Option("--end-date", help="Inclusive ISO end date (YYYY-MM-DD)."),
        ],
        family: Annotated[
            list[str] | None,
            typer.Option(
                "--family",
                help="Expected report family name (repeatable).",
            ),
        ] = None,
        not_expected_json: Annotated[
            str | None,
            typer.Option(
                "--not-expected-json",
                help="Inline JSON array (or @path) of {'family', 'date'} exclusions.",
            ),
        ] = None,
        not_expected_file: Annotated[
            str | None,
            typer.Option(
                "--not-expected-file",
                help="File path (or '-' for stdin) with JSON exclusion array.",
            ),
        ] = None,
        timezone: Annotated[
            str,
            typer.Option(
                "--timezone",
                help="IANA timezone for open-day and week boundary calculations.",
            ),
        ] = "Asia/Seoul",
    ) -> int:
        """Compute deterministic temporal packet coverage across a date range.

        Args:
            project: Project identity whose packets are evaluated.
            start_date: Inclusive ISO start date.
            end_date: Inclusive ISO end date.
            family: Optional list of expected report families.
            not_expected_json: Optional inline JSON array or ``@path`` of exclusions.
            not_expected_file: Optional file path or ``-`` for stdin exclusions JSON.
            timezone: IANA timezone name.

        Returns:
            Process-style exit code.
        """
        not_expected = InputPayloadReader.read_string_map_list(
            not_expected_json,
            not_expected_file,
            field_name="not-expected",
        )

        async def operation() -> JSONValue:
            gateway = CompactHttpGateway(maintenance_command_context.build_api_client())
            return await gateway.temporal_coverage(
                project=project,
                start_date=start_date,
                end_date=end_date,
                families=family,
                not_expected=not_expected,
                timezone=timezone,
            )

        return run_json_command(operation, error_prefix="Alexandria API error")

    @staticmethod
    def refresh(
        project: ProjectOption = None,
        max_compact_age_days: MaxCompactAgeDaysOption = 30,
        apply: ApplyOption = False,
        force: ForceOption = False,
        covered_to: CoveredToOption = None,
        draft_only: Annotated[
            bool,
            typer.Option(
                "--draft-only",
                help="Create a DRAFT compact for semantic editing instead of CURRENT.",
            ),
        ] = False,
        source_refs_json: Annotated[
            str | None,
            typer.Option(
                "--source-refs-json",
                help="Inline JSON array (or @path) of explicit source references.",
            ),
        ] = None,
        source_refs_file: Annotated[
            str | None,
            typer.Option(
                "--source-refs-file",
                help="File path (or '-' for stdin) containing JSON source references.",
            ),
        ] = None,
        semantic_template: Annotated[
            str | None,
            typer.Option(
                "--semantic-template",
                help="Inline template text or JSON object mapping section names.",
            ),
        ] = None,
        semantic_template_file: Annotated[
            str | None,
            typer.Option(
                "--semantic-template-file",
                help="File path (or '-' for stdin) containing semantic template text/JSON.",
            ),
        ] = None,
        final_markdown: Annotated[
            str | None,
            typer.Option(
                "--final-markdown",
                help="Optional final agent-edited Markdown body.",
            ),
        ] = None,
        final_markdown_file: Annotated[
            str | None,
            typer.Option(
                "--final-markdown-file",
                "--body-file",
                help="File path (or '-' for stdin) containing final Markdown body.",
            ),
        ] = None,
    ) -> int:
        """Plan or apply a CURRENT or DRAFT Memory Compact refresh.

        Args:
            project: Optional project scope filter.
            max_compact_age_days: Maximum acceptable age for CURRENT compact freshness.
            apply: Persist the generated compact when refresh is required or forced.
            force: Refresh even when readiness is already fresh.
            covered_to: Optional deterministic ISO-8601 coverage end timestamp.
            draft_only: Create a DRAFT artifact for semantic editing.
            source_refs_json: Optional inline JSON array or ``@path`` of source refs.
            source_refs_file: Optional file path or ``-`` for source refs JSON.
            semantic_template: Optional inline semantic template text or JSON map.
            semantic_template_file: Optional file path or ``-`` for semantic template.
            final_markdown: Optional inline final Markdown body.
            final_markdown_file: Optional file path or ``-`` for final Markdown body.

        Returns:
            Process-style exit code.
        """
        source_refs = InputPayloadReader.read_json_object_list(
            source_refs_json,
            source_refs_file,
            field_name="source-refs",
        )
        template_value = InputPayloadReader.read_semantic_template(
            semantic_template,
            semantic_template_file,
        )
        markdown_value = InputPayloadReader.read_text(
            final_markdown,
            final_markdown_file,
            field_name="final-markdown",
        )

        async def operation() -> JSONValue:
            gateway = CompactHttpGateway(maintenance_command_context.build_api_client())
            return await gateway.refresh_current(
                project=project,
                max_compact_age_days=max_compact_age_days,
                apply=apply,
                force=force,
                covered_to=covered_to,
                draft_only=draft_only,
                source_refs=source_refs,
                semantic_template=template_value,
                final_markdown=markdown_value,
            )

        return run_json_command(operation, error_prefix="Alexandria API error")

    @staticmethod
    def get(
        project: ProjectOption = None,
        compact_id: Annotated[
            str | None,
            typer.Option(
                "--compact-id",
                help="Exact Memory Compact identifier to read.",
            ),
        ] = None,
        list_artifacts: Annotated[
            bool,
            typer.Option(
                "--list",
                "--list-artifacts",
                help="List paginated compact artifacts instead of reading one compact.",
            ),
        ] = False,
        status: Annotated[
            MemoryCompactStatus | None,
            typer.Option(
                "--status",
                case_sensitive=True,
                help="Optional lifecycle filter when listing compact artifacts.",
            ),
        ] = None,
        limit: Annotated[
            int,
            typer.Option("--limit", help="Maximum artifacts per page when listing."),
        ] = 20,
        offset: Annotated[
            int,
            typer.Option("--offset", help="Pagination offset when listing."),
        ] = 0,
    ) -> int:
        """Read the CURRENT compact, read one compact by id, or list paginated compacts.

        Args:
            project: Optional project scope filter.
            compact_id: Optional exact compact identifier.
            list_artifacts: Whether to list paginated compact artifacts.
            status: Optional lifecycle filter for listing.
            limit: Maximum number of listed artifacts.
            offset: Pagination offset for listing.

        Returns:
            Process-style exit code.
        """

        async def operation() -> JSONValue:
            gateway = CompactHttpGateway(maintenance_command_context.build_api_client())
            return await gateway.get_compact(
                project=project,
                compact_id=compact_id,
                list_artifacts=list_artifacts,
                status=status,
                limit=limit,
                offset=offset,
            )

        return run_json_command(operation, error_prefix="Alexandria API error")


class CompactDraftCommands:
    """Typer command handlers for semantic draft edit, review, and promotion."""

    @staticmethod
    def edit(
        compact_id: Annotated[
            str,
            typer.Option("--compact-id", help="Canonical DRAFT compact identifier."),
        ],
        expected_draft_hash: Annotated[
            str,
            typer.Option(
                "--expected-draft-hash",
                help="Snapshot digest from the prior draft response.",
            ),
        ],
        body: Annotated[
            str | None,
            typer.Option(
                "--body",
                "--markdown-body",
                help="Inline replacement Markdown body.",
            ),
        ] = None,
        body_file: Annotated[
            str | None,
            typer.Option(
                "--body-file",
                help="UTF-8 file path (or '-' for stdin) containing replacement Markdown.",
            ),
        ] = None,
    ) -> int:
        """Replace a DRAFT compact body behind its exact snapshot hash fence.

        Args:
            compact_id: Canonical draft identifier.
            expected_draft_hash: Prior draft snapshot hash fence.
            body: Optional inline Markdown body.
            body_file: Optional file path or ``-`` for stdin Markdown body.

        Returns:
            Process-style exit code.
        """
        markdown_body = InputPayloadReader.read_text(
            body,
            body_file,
            field_name="body",
            required=True,
        )
        if markdown_body is None:
            raise ValueError("One of --body or --body-file is required")

        async def operation() -> JSONValue:
            gateway = CompactDraftHttpGateway(
                maintenance_command_context.build_api_client()
            )
            return await gateway.edit_draft(
                compact_id=compact_id,
                markdown_body=markdown_body,
                expected_draft_hash=expected_draft_hash,
            )

        return run_json_command(operation, error_prefix="Alexandria API error")

    @staticmethod
    def review(
        compact_id: Annotated[
            str,
            typer.Option("--compact-id", help="Memory Compact identifier to review."),
        ],
    ) -> int:
        """Review a Memory Compact draft against the 20/20 quality rubric.

        Args:
            compact_id: Memory Compact identifier.

        Returns:
            Process-style exit code.
        """

        async def operation() -> JSONValue:
            gateway = CompactDraftHttpGateway(
                maintenance_command_context.build_api_client()
            )
            return await gateway.review_draft(compact_id=compact_id)

        return run_json_command(operation, error_prefix="Alexandria API error")

    @staticmethod
    def apply(
        compact_id: Annotated[
            str,
            typer.Option("--compact-id", help="Reviewed Memory Compact identifier."),
        ],
        expected_review_hash: Annotated[
            str,
            typer.Option(
                "--expected-review-hash",
                help="Review receipt hash returned by a passing review.",
            ),
        ],
    ) -> int:
        """Promote a reviewed Memory Compact draft to CURRENT behind its receipt fence.

        Args:
            compact_id: Reviewed Memory Compact identifier.
            expected_review_hash: Review receipt hash from prior review.

        Returns:
            Process-style exit code.
        """

        async def operation() -> JSONValue:
            gateway = CompactDraftHttpGateway(
                maintenance_command_context.build_api_client()
            )
            return await gateway.apply_reviewed(
                compact_id=compact_id,
                expected_review_hash=expected_review_hash,
            )

        return run_json_command(operation, error_prefix="Alexandria API error")


compact_app = typer.Typer(
    help="Inspect Memory Steward readiness, temporal coverage, and Memory Compacts.",
    no_args_is_help=True,
    add_completion=False,
)
compact_app.command("readiness")(CompactStewardCommands.readiness)
compact_app.command("coverage")(CompactStewardCommands.coverage)
compact_app.command("refresh")(CompactStewardCommands.refresh)
compact_app.command("get")(CompactStewardCommands.get)
compact_app.command("edit")(CompactDraftCommands.edit)
compact_app.command("review")(CompactDraftCommands.review)
compact_app.command("apply")(CompactDraftCommands.apply)
