"""Typer commands for operational diagnostics, verification, recovery, and maintenance queues."""

from __future__ import annotations

from typing import Annotated

import typer

import app.cli.maintenance_command_context as maintenance_command_context
from app.cli.gateways.ops_http_gateway import (
    OpsMaintenanceHttpGateway,
    OpsStatusHttpGateway,
)
from app.cli.input_payload_reader import InputPayloadReader
from app.cli.type_validate.command_option_enums import MaintenanceQueueAction
from app.shared.types.extra_types import JSONObject


def _build_verify_payload(
    *,
    note_id: str | None,
    path: str | None,
    project: str | None,
    report: str | None,
    date: str | None,
    entity: str | None,
    edition: str | None,
    json_inline: str | None,
    json_file: str | None,
) -> JSONObject:
    """Build a verified-upsert selector payload from CLI flags or JSON input.

    Args:
        note_id: Optional exact note identifier selector.
        path: Optional exact managed vault path selector.
        project: Optional logical identity project slug.
        report: Optional logical identity report family.
        date: Optional logical identity ISO date (``YYYY-MM-DD``).
        entity: Optional logical identity entity slug.
        edition: Optional logical identity edition qualifier.
        json_inline: Optional inline JSON object or ``@path``.
        json_file: Optional file path or ``-`` for stdin JSON selector.

    Returns:
        Selector JSON object suitable for ``POST /obsidian/verified-upsert/verify``.

    Raises:
        ValueError: When conflicting flags or incomplete logical identity fields are provided.
    """
    json_payload = InputPayloadReader.read_json_object(
        json_inline,
        json_file,
        field_name="json",
    )
    identity_fields = (project, report, date, entity, edition)
    if json_payload is not None:
        if (
            note_id is not None
            or path is not None
            or any(value is not None for value in identity_fields)
        ):
            raise ValueError(
                "Cannot combine --json/--json-file with explicit verify selector flags"
            )
        return json_payload
    payload: JSONObject = {}
    if note_id is not None:
        payload["note_id"] = note_id
    if path is not None:
        payload["path"] = path
    if any(value is not None for value in identity_fields):
        if project is None or report is None or date is None or entity is None:
            raise ValueError(
                "Logical identity verification requires --project, --report, --date, and --entity"
            )
        identity: JSONObject = {
            "project": project,
            "report": report,
            "date": date,
            "entity": entity,
        }
        if edition is not None:
            identity["edition"] = edition
        payload["identity"] = identity
    return payload


class OpsDiagnosticsCommands:
    """Typer command handlers for readiness, RAG status, and note verification."""

    @staticmethod
    def readiness() -> int:
        """Read operational database, vault, graph, and RAG readiness.

        Returns:
            Process-style exit code.
        """

        return maintenance_command_context.run_api_command(
            lambda client: OpsStatusHttpGateway(client).operational_readiness()
        )

    @staticmethod
    def rag_status() -> int:
        """Read Context RAG FTS, vector, and embedding health status.

        Returns:
            Process-style exit code.
        """

        return maintenance_command_context.run_api_command(
            lambda client: OpsStatusHttpGateway(client).rag_status()
        )

    @staticmethod
    def verify(
        note_id: Annotated[
            str | None,
            typer.Option("--note-id", help="Exact note identifier to verify."),
        ] = None,
        path: Annotated[
            str | None,
            typer.Option("--path", help="Exact managed path to verify."),
        ] = None,
        project: Annotated[
            str | None,
            typer.Option("--project", help="Logical identity project slug."),
        ] = None,
        report: Annotated[
            str | None,
            typer.Option("--report", help="Logical identity report family."),
        ] = None,
        date: Annotated[
            str | None,
            typer.Option("--date", help="Logical identity ISO date (YYYY-MM-DD)."),
        ] = None,
        entity: Annotated[
            str | None,
            typer.Option("--entity", help="Logical identity entity identifier."),
        ] = None,
        edition: Annotated[
            str | None,
            typer.Option("--edition", help="Optional logical identity edition."),
        ] = None,
        json_inline: Annotated[
            str | None,
            typer.Option(
                "--json",
                help="Inline JSON selector object (or @path) for verification.",
            ),
        ] = None,
        json_file: Annotated[
            str | None,
            typer.Option(
                "--json-file",
                help="File path (or '-' for stdin) containing verification selector JSON.",
            ),
        ] = None,
    ) -> int:
        """Diagnose one exact or logical note across canonical source, index, and graph state.

        Args:
            note_id: Optional exact note identifier.
            path: Optional exact managed vault path.
            project: Optional logical identity project slug.
            report: Optional logical identity report family.
            date: Optional logical identity ISO date.
            entity: Optional logical identity entity slug.
            edition: Optional logical identity edition qualifier.
            json_inline: Optional inline JSON selector object or ``@path``.
            json_file: Optional file path or ``-`` for selector JSON.

        Returns:
            Process-style exit code.
        """
        payload = _build_verify_payload(
            note_id=note_id,
            path=path,
            project=project,
            report=report,
            date=date,
            entity=entity,
            edition=edition,
            json_inline=json_inline,
            json_file=json_file,
        )

        return maintenance_command_context.run_api_command(
            lambda client: OpsStatusHttpGateway(client).verify_note(payload=payload)
        )


class OpsMaintenanceCommands:
    """Typer command handlers for operational recovery, embedding reindex, and DLQ queues."""

    @staticmethod
    def recover(
        reindex_vault: Annotated[
            bool,
            typer.Option(
                "--reindex-vault",
                help="Directly rebuild the Vault metadata index and PostgreSQL graph projection.",
            ),
        ] = False,
    ) -> int:
        """Directly rebuild the Vault metadata index and PostgreSQL graph projection.

        Args:
            reindex_vault: Explicit flag alias for direct Vault index and graph projection rebuild.

        Returns:
            Process-style exit code.
        """

        del reindex_vault
        return maintenance_command_context.run_api_command(
            lambda client: OpsMaintenanceHttpGateway(client).recover()
        )

    @staticmethod
    def reindex(
        requested_by: Annotated[
            str,
            typer.Option(
                "--requested-by",
                help="Operator or automation identity recorded on the reindex job.",
            ),
        ] = "cli",
        source_id: Annotated[
            str,
            typer.Option(
                "--source-id",
                help="Stable source identifier used for duplicate suppression.",
            ),
        ] = "manual",
        limit: Annotated[
            int,
            typer.Option(
                "--limit",
                help="Maximum Context chunks to reindex (1..1000).",
            ),
        ] = 250,
        force: Annotated[
            bool,
            typer.Option(
                "--force",
                help="Rebuild matching embeddings even when already current.",
            ),
        ] = False,
    ) -> int:
        """Queue a bounded Context embedding reindex job in the maintenance worker.

        Args:
            requested_by: Operator or automation identity.
            source_id: Stable duplicate-suppression source identifier.
            limit: Maximum chunks to process.
            force: Whether to force rebuilding current embeddings.

        Returns:
            Process-style exit code.
        """

        return maintenance_command_context.run_api_command(
            lambda client: OpsMaintenanceHttpGateway(client).reindex_embeddings(
                requested_by=requested_by,
                source_id=source_id,
                limit=limit,
                force=force,
            )
        )

    @staticmethod
    def queue(
        action: Annotated[
            MaintenanceQueueAction,
            typer.Option(
                "--action",
                case_sensitive=True,
                help="Queue inspection, job poll, or DLQ operation to execute.",
            ),
        ] = MaintenanceQueueAction.QUEUE_STATUS,
        job_id: Annotated[
            list[str] | None,
            typer.Option(
                "--job-id",
                help="Maintenance job identifier to poll when action=jobs (repeatable, 1..50).",
            ),
        ] = None,
        entry_id: Annotated[
            str | None,
            typer.Option(
                "--entry-id",
                help="Dead-letter job id for dlq_inspect or dlq_retry.",
            ),
        ] = None,
        limit: Annotated[
            int,
            typer.Option(
                "--limit",
                help="Maximum dead-letter entries returned when action=dlq_list.",
            ),
        ] = 50,
        apply: Annotated[
            bool,
            typer.Option(
                "--apply",
                help="Execute dlq_retry requeue instead of previewing dry-run admissibility.",
            ),
        ] = False,
        reason: Annotated[
            str,
            typer.Option(
                "--reason",
                help="Operator rationale recorded for dlq_retry.",
            ),
        ] = "operator inspection",
    ) -> int:
        """Inspect maintenance queue status, poll jobs, or inspect/retry DLQ entries.

        Args:
            action: Maintenance queue or DLQ operation.
            job_id: Repeatable job identifiers for ``jobs`` (or single target for DLQ actions).
            entry_id: Dead-letter job identifier for ``dlq_inspect`` or ``dlq_retry``.
            limit: Maximum entries returned for ``dlq_list``.
            apply: Execute requeue when True on ``dlq_retry``; preview when False.
            reason: Rationale recorded on retry.

        Returns:
            Process-style exit code.
        """

        return maintenance_command_context.run_api_command(
            lambda client: OpsMaintenanceHttpGateway(client).maintenance_queue(
                action=action,
                job_ids=job_id,
                entry_id=entry_id,
                limit=limit,
                dry_run=not apply,
                reason=reason,
            )
        )


ops_app = typer.Typer(
    help="Inspect operational readiness, RAG health, vault rebuilds, and maintenance queues.",
    no_args_is_help=True,
    add_completion=False,
    rich_markup_mode=None,
)
ops_app.command("readiness")(OpsDiagnosticsCommands.readiness)
ops_app.command("rag-status")(OpsDiagnosticsCommands.rag_status)
ops_app.command("verify")(OpsDiagnosticsCommands.verify)
ops_app.command("recover")(OpsMaintenanceCommands.recover)
ops_app.command("reindex")(OpsMaintenanceCommands.reindex)
ops_app.command("queue")(OpsMaintenanceCommands.queue)
