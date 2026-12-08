"""Typer commands for Alexandria graph care, orphan census, and typed relations."""

from __future__ import annotations

from typing import Annotated

import typer

from app.cli import maintenance_command_context
from app.cli.gateways.graph_http_gateway import GraphHttpGateway
from app.cli.input_payload_reader import InputPayloadReader
from app.cli.output import run_json_command
from app.cli.type_validate.command_option_enums import GraphCareAction, OrphanDecision
from app.obsidian.domain.event_enum.obsidian_enums import ObsidianRelationType
from app.shared.types.extra_types import JSONValue


def _resolve_relate_arguments(
    *,
    source_note_id: str | None,
    target_note_id: str | None,
    relation: ObsidianRelationType | None,
    idempotency_key: str | None,
    expected_source_hash: str | None,
    json_inline: str | None,
    json_file: str | None,
) -> tuple[str, str, ObsidianRelationType, str, str | None]:
    """Resolve relate command inputs from explicit flags or a JSON payload.

    Args:
        source_note_id: Optional source note identifier.
        target_note_id: Optional target note identifier.
        relation: Optional typed relation kind.
        idempotency_key: Optional replay-safe idempotency key.
        expected_source_hash: Optional 64-char source SHA-256 CAS hash.
        json_inline: Optional inline JSON object or ``@path``.
        json_file: Optional JSON file path or ``-`` for stdin.

    Returns:
        Validated tuple ``(source_note_id, target_note_id, relation, idempotency_key, expected_source_hash)``.

    Raises:
        ValueError: When conflicting flags, missing required fields, or wrong JSON types are supplied.
    """
    payload = InputPayloadReader.read_json_object(
        json_inline,
        json_file,
        field_name="json",
    )
    if payload is not None:
        if any(
            value is not None
            for value in (
                source_note_id,
                target_note_id,
                relation,
                idempotency_key,
                expected_source_hash,
            )
        ):
            raise ValueError(
                "Cannot combine --json/--json-file with explicit relate options"
            )
        raw_source = payload.get("source_note_id")
        raw_target = payload.get("target_note_id")
        raw_relation = payload.get("relation")
        raw_key = payload.get("idempotency_key")
        raw_hash = payload.get("expected_source_hash")
        if (
            not isinstance(raw_source, str)
            or not isinstance(raw_target, str)
            or not isinstance(raw_relation, str)
            or not isinstance(raw_key, str)
        ):
            raise ValueError(
                "relate JSON requires string source_note_id, target_note_id, relation, and idempotency_key"
            )
        if raw_hash is not None and not isinstance(raw_hash, str):
            raise ValueError("expected_source_hash must be a string")
        return (
            raw_source,
            raw_target,
            ObsidianRelationType(raw_relation),
            raw_key,
            raw_hash,
        )
    if (
        source_note_id is None
        or target_note_id is None
        or relation is None
        or idempotency_key is None
    ):
        raise ValueError(
            "relate requires --source-note-id, --target-note-id, --relation, and --idempotency-key "
            "(or --json/--json-file)"
        )
    return (
        source_note_id,
        target_note_id,
        relation,
        idempotency_key,
        expected_source_hash,
    )


class GraphCliCommands:
    """Typer command handlers for graph care and typed note relations."""

    @staticmethod
    def care(
        action: Annotated[
            GraphCareAction,
            typer.Option(
                "--action",
                case_sensitive=True,
                help="Graph care operation to execute.",
            ),
        ] = GraphCareAction.PROJECTION_STATUS,
        project: Annotated[
            str | None,
            typer.Option("--project", help="Optional project filter for list_orphans."),
        ] = None,
        note_id: Annotated[
            str | None,
            typer.Option(
                "--note-id",
                help="Note identifier for issues, status, acknowledge, or suggestions.",
            ),
        ] = None,
        path: Annotated[
            str | None,
            typer.Option(
                "--path",
                help="Vault-relative note path for list_issues or suggest_relations.",
            ),
        ] = None,
        code: Annotated[
            str | None,
            typer.Option("--code", help="Optional issue code filter for list_issues."),
        ] = None,
        decision: Annotated[
            OrphanDecision | None,
            typer.Option(
                "--decision",
                case_sensitive=True,
                help="Orphan disposition for acknowledge_orphan.",
            ),
        ] = None,
        reason: Annotated[
            str | None,
            typer.Option(
                "--reason",
                help="Rationale required when acknowledging IGNORED_WITH_REASON.",
            ),
        ] = None,
        acknowledged_by: Annotated[
            str,
            typer.Option(
                "--acknowledged-by",
                help="Operator or agent identity for acknowledge_orphan.",
            ),
        ] = "agent",
        limit: Annotated[
            int,
            typer.Option(
                "--limit",
                help="Maximum issues, orphans, or relation suggestions to return.",
            ),
        ] = 50,
        cursor: Annotated[
            str | None,
            typer.Option(
                "--cursor",
                help="Keyset pagination cursor for list_issues or list_orphans.",
            ),
        ] = None,
    ) -> int:
        """Inspect or rebuild graph projection, audit link/orphan debt, or suggest relations.

        Args:
            action: Graph care operation to perform.
            project: Optional project filter.
            note_id: Optional note identifier.
            path: Optional vault-relative note path.
            code: Optional issue code filter.
            decision: Optional orphan acknowledgement disposition.
            reason: Optional acknowledgement rationale.
            acknowledged_by: Operator or agent identity.
            limit: Maximum records returned.
            cursor: Optional pagination cursor.

        Returns:
            Process-style exit code.
        """

        async def operation() -> JSONValue:
            gateway = GraphHttpGateway(maintenance_command_context.build_api_client())
            return await gateway.care(
                action=action,
                project=project,
                note_id=note_id,
                path=path,
                code=code,
                decision=decision,
                reason=reason,
                acknowledged_by=acknowledged_by,
                limit=limit,
                cursor=cursor,
            )

        return run_json_command(operation, error_prefix="Alexandria API error")

    @staticmethod
    def relate(
        source_note_id: Annotated[
            str | None,
            typer.Option("--source-note-id", help="Existing source note identifier."),
        ] = None,
        target_note_id: Annotated[
            str | None,
            typer.Option("--target-note-id", help="Existing target note identifier."),
        ] = None,
        relation: Annotated[
            ObsidianRelationType | None,
            typer.Option(
                "--relation",
                case_sensitive=True,
                help="Typed frontmatter relation kind.",
            ),
        ] = None,
        idempotency_key: Annotated[
            str | None,
            typer.Option(
                "--idempotency-key",
                help="Replay-safe idempotency key for this relation.",
            ),
        ] = None,
        expected_source_hash: Annotated[
            str | None,
            typer.Option(
                "--expected-source-hash",
                help="Optional 64-character SHA-256 CAS hash for the source note.",
            ),
        ] = None,
        json_inline: Annotated[
            str | None,
            typer.Option(
                "--json",
                help="Inline JSON object (or @path) containing relate request fields.",
            ),
        ] = None,
        json_file: Annotated[
            str | None,
            typer.Option(
                "--json-file",
                help="File path (or '-' for stdin) containing relate request JSON.",
            ),
        ] = None,
    ) -> int:
        """Persist one typed relation between two existing managed notes.

        Args:
            source_note_id: Existing source note identifier.
            target_note_id: Existing target note identifier.
            relation: Typed relation kind.
            idempotency_key: Replay-safe idempotency key.
            expected_source_hash: Optional source SHA-256 CAS hash.
            json_inline: Optional inline JSON request object or ``@path``.
            json_file: Optional file path or ``-`` for JSON request object.

        Returns:
            Process-style exit code.
        """
        (
            resolved_source,
            resolved_target,
            resolved_relation,
            resolved_key,
            resolved_hash,
        ) = _resolve_relate_arguments(
            source_note_id=source_note_id,
            target_note_id=target_note_id,
            relation=relation,
            idempotency_key=idempotency_key,
            expected_source_hash=expected_source_hash,
            json_inline=json_inline,
            json_file=json_file,
        )

        async def operation() -> JSONValue:
            gateway = GraphHttpGateway(maintenance_command_context.build_api_client())
            return await gateway.relate(
                source_note_id=resolved_source,
                target_note_id=resolved_target,
                relation=resolved_relation,
                idempotency_key=resolved_key,
                expected_source_hash=resolved_hash,
            )

        return run_json_command(operation, error_prefix="Alexandria API error")


graph_app = typer.Typer(
    help="Audit graph projection health, orphan census debt, and typed note relations.",
    no_args_is_help=True,
    add_completion=False,
)
graph_app.command("care")(GraphCliCommands.care)
graph_app.command("relate")(GraphCliCommands.relate)
