"""Typer commands for operational diagnostics, verification, recovery, and maintenance queues."""

from __future__ import annotations

from typing import Annotated

import typer

from app.cli import maintenance_command_context
from app.cli.gateways.ops_http_gateway import (
    OpsMaintenanceHttpGateway,
    OpsStatusHttpGateway,
)
from app.cli.input_payload_reader import InputPayloadReader
from app.cli.output import run_json_command
from app.cli.type_validate.command_option_enums import MaintenanceQueueAction
from app.operations.domain.event_enum.maintenance_job_enums import (
    MaintenanceDeadLetterRetirementClassification,
)
from app.shared.types.extra_types import JSONObject, JSONValue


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
    """Typer command handlers for readiness, RAG status, skill contracts, and note verification."""

    @staticmethod
    def readiness() -> int:
        """Read operational database, vault, graph, and RAG readiness.

        Returns:
            Process-style exit code.
        """

        async def operation() -> JSONValue:
            gateway = OpsStatusHttpGateway(
                maintenance_command_context.build_api_client()
            )
            return await gateway.operational_readiness()

        return run_json_command(operation, error_prefix="Alexandria API error")

    @staticmethod
    def rag_status() -> int:
        """Read Context RAG FTS, vector, and embedding health status.

        Returns:
            Process-style exit code.
        """

        async def operation() -> JSONValue:
            gateway = OpsStatusHttpGateway(
                maintenance_command_context.build_api_client()
            )
            return await gateway.rag_status()

        return run_json_command(operation, error_prefix="Alexandria API error")

    @staticmethod
    def skill_contract() -> int:
        """Compare repository skill bundles against the live runtime contract.

        Returns:
            Process-style exit code.
        """

        async def operation() -> JSONValue:
            gateway = OpsStatusHttpGateway(
                maintenance_command_context.build_api_client()
            )
            return await gateway.skill_contract_status()

        return run_json_command(operation, error_prefix="Alexandria API error")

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

        async def operation() -> JSONValue:
            gateway = OpsStatusHttpGateway(
                maintenance_command_context.build_api_client()
            )
            return await gateway.verify_note(payload=payload)

        return run_json_command(operation, error_prefix="Alexandria API error")


class OpsMaintenanceCommands:
    """Typer command handlers for operational recovery, embedding reindex, and DLQ queues."""

    @staticmethod
    def recover(
        apply: Annotated[
            bool,
            typer.Option(
                "--apply",
                help="Apply the planned recovery run instead of returning a dry-run plan.",
            ),
        ] = False,
        trigger: Annotated[
            str,
            typer.Option("--trigger", help="Recovery plan or run trigger label."),
        ] = "manual",
        actor: Annotated[
            str,
            typer.Option("--actor", help="Operator or agent requesting recovery."),
        ] = "Hermes",
        idempotency_key: Annotated[
            str | None,
            typer.Option(
                "--idempotency-key",
                help="Optional for dry-run; required when --apply is set.",
            ),
        ] = None,
        parent_run_id: Annotated[
            str | None,
            typer.Option(
                "--parent-run-id",
                help="Optional parent recovery run identifier.",
            ),
        ] = None,
        expected_plan_hash: Annotated[
            str | None,
            typer.Option(
                "--expected-plan-hash",
                help="Exact 64-char hex plan hash required when --apply is set.",
            ),
        ] = None,
        run_id: Annotated[
            str | None,
            typer.Option(
                "--run-id",
                help="Existing recovery run identifier to inspect instead of planning/applying.",
            ),
        ] = None,
        reindex_vault: Annotated[
            bool,
            typer.Option(
                "--reindex-vault",
                help="Directly rebuild the Vault metadata index cache.",
            ),
        ] = False,
    ) -> int:
        """Plan/apply operational recovery, read a persisted run, or rebuild the vault index.

        Args:
            apply: Execute planned recovery when True; dry-run plan when False.
            trigger: Recovery trigger source.
            actor: Requesting operator or agent.
            idempotency_key: Required idempotency key when applying recovery.
            parent_run_id: Optional parent recovery run identifier.
            expected_plan_hash: Required plan hash when applying recovery.
            run_id: Optional persisted recovery run id to inspect.
            reindex_vault: Trigger direct Vault index rebuild when True.

        Returns:
            Process-style exit code.
        """

        async def operation() -> JSONValue:
            gateway = OpsMaintenanceHttpGateway(
                maintenance_command_context.build_api_client()
            )
            return await gateway.recover(
                dry_run=not apply,
                trigger=trigger,
                actor=actor,
                idempotency_key=idempotency_key,
                parent_run_id=parent_run_id,
                expected_plan_hash=expected_plan_hash,
                run_id=run_id,
                reindex_vault=reindex_vault,
            )

        return run_json_command(operation, error_prefix="Alexandria API error")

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

        async def operation() -> JSONValue:
            gateway = OpsMaintenanceHttpGateway(
                maintenance_command_context.build_api_client()
            )
            return await gateway.reindex_embeddings(
                requested_by=requested_by,
                source_id=source_id,
                limit=limit,
                force=force,
            )

        return run_json_command(operation, error_prefix="Alexandria API error")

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
                help="Dead-letter entry id for dlq_inspect/reconcile/retry/retire.",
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
                help="Operator rationale recorded for dlq_retry or dlq_retire.",
            ),
        ] = "operator inspection",
        classification: Annotated[
            MaintenanceDeadLetterRetirementClassification | None,
            typer.Option(
                "--classification",
                case_sensitive=True,
                help="Terminal classification required when action=dlq_retire.",
            ),
        ] = None,
        retired_by: Annotated[
            str,
            typer.Option(
                "--retired-by",
                help="Operator or automation identity recorded for dlq_retire.",
            ),
        ] = "cli",
    ) -> int:
        """Inspect maintenance queue status, poll jobs, or reconcile/retry/retire DLQ entries.

        Args:
            action: Maintenance queue or DLQ operation.
            job_id: Repeatable job identifiers for ``jobs``.
            entry_id: Dead-letter entry identifier for single-entry DLQ actions.
            limit: Maximum entries returned for ``dlq_list``.
            apply: Execute requeue when True on ``dlq_retry``; preview when False.
            reason: Rationale recorded on retry or retirement.
            classification: Terminal classification required for ``dlq_retire``.
            retired_by: Retiring actor recorded for ``dlq_retire``.

        Returns:
            Process-style exit code.
        """

        async def operation() -> JSONValue:
            gateway = OpsMaintenanceHttpGateway(
                maintenance_command_context.build_api_client()
            )
            return await gateway.maintenance_queue(
                action=action,
                job_ids=job_id,
                entry_id=entry_id,
                limit=limit,
                dry_run=not apply,
                reason=reason,
                classification=classification,
                retired_by=retired_by,
            )

        return run_json_command(operation, error_prefix="Alexandria API error")


ops_app = typer.Typer(
    help="Inspect operational readiness, RAG health, recovery plans, and maintenance queues.",
    no_args_is_help=True,
    add_completion=False,
)
ops_app.command("readiness")(OpsDiagnosticsCommands.readiness)
ops_app.command("rag-status")(OpsDiagnosticsCommands.rag_status)
ops_app.command("skill-contract")(OpsDiagnosticsCommands.skill_contract)
ops_app.command("verify")(OpsDiagnosticsCommands.verify)
ops_app.command("recover")(OpsMaintenanceCommands.recover)
ops_app.command("reindex")(OpsMaintenanceCommands.reindex)
ops_app.command("queue")(OpsMaintenanceCommands.queue)
