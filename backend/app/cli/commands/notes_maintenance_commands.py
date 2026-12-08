"""Typer commands for managed note repair, safe move plans, and mutation outcomes."""

from __future__ import annotations

from typing import Annotated

import typer

from app.cli import maintenance_command_context
from app.cli.gateways.notes_http_gateway import NotesHttpGateway
from app.cli.input_payload_reader import InputPayloadReader
from app.cli.output import run_json_command
from app.cli.type_validate.command_option_enums import MutationOperationKindOption
from app.shared.types.extra_types import JSONValue


def _resolve_outcome_arguments(
    *,
    operation: MutationOperationKindOption,
    idempotency_key: str | None,
    mutation_id: str | None,
    json_inline: str | None,
    json_file: str | None,
) -> tuple[MutationOperationKindOption, str | None, str | None]:
    """Resolve mutation outcome query options from explicit flags or JSON input.

    Args:
        operation: Default or explicit mutation operation kind.
        idempotency_key: Optional explicit idempotency key.
        mutation_id: Optional explicit direct mutation identifier.
        json_inline: Optional inline JSON object or ``@path``.
        json_file: Optional JSON file path or ``-`` for stdin.

    Returns:
        Tuple of ``(operation, idempotency_key, mutation_id)``.

    Raises:
        ValueError: When JSON input conflicts with explicit selector flags or contains invalid types.
    """
    payload = InputPayloadReader.read_json_object(
        json_inline,
        json_file,
        field_name="json",
    )
    if payload is None:
        return operation, idempotency_key, mutation_id
    if idempotency_key is not None or mutation_id is not None:
        raise ValueError(
            "Cannot combine --json/--json-file with --idempotency-key or --mutation-id"
        )
    raw_operation = payload.get(
        "operation", MutationOperationKindOption.NOTE_WRITE.value
    )
    if not isinstance(raw_operation, str):
        raise ValueError("operation must be a string")
    resolved_operation = MutationOperationKindOption(raw_operation)
    raw_key = payload.get("idempotency_key")
    if raw_key is not None and not isinstance(raw_key, str):
        raise ValueError("idempotency_key must be a string")
    raw_mutation_id = payload.get("mutation_id")
    if raw_mutation_id is not None and not isinstance(raw_mutation_id, str):
        raise ValueError("mutation_id must be a string")
    return resolved_operation, raw_key, raw_mutation_id


class NotesMaintenanceCommands:
    """Typer command handlers for note repair, vault move plans, and mutation outcomes."""

    @staticmethod
    def repair(
        path: Annotated[
            str,
            typer.Option("--path", help="Vault-relative Markdown path to repair."),
        ],
        expected_content_hash: Annotated[
            str,
            typer.Option(
                "--expected-content-hash",
                help="Raw-source SHA-256 content hash for CAS validation.",
            ),
        ],
        frontmatter_json: Annotated[
            str | None,
            typer.Option(
                "--frontmatter-json",
                help="Inline JSON object (or @path) for byte-preserving frontmatter repair.",
            ),
        ] = None,
        frontmatter_file: Annotated[
            str | None,
            typer.Option(
                "--frontmatter-file",
                help="File path (or '-' for stdin) containing replacement frontmatter JSON.",
            ),
        ] = None,
        raw: Annotated[
            str | None,
            typer.Option(
                "--raw",
                help="Inline full replacement Markdown source for malformed fences.",
            ),
        ] = None,
        raw_file: Annotated[
            str | None,
            typer.Option(
                "--raw-file",
                help="UTF-8 file path (or '-' for stdin) containing full raw Markdown source.",
            ),
        ] = None,
    ) -> int:
        """Repair note frontmatter (preserving body bytes) or full raw source behind CAS.

        Args:
            path: Vault-relative Markdown path.
            expected_content_hash: Observed raw-source SHA-256 hash.
            frontmatter_json: Optional inline replacement frontmatter JSON or ``@path``.
            frontmatter_file: Optional file path or ``-`` for frontmatter JSON.
            raw: Optional inline raw Markdown source.
            raw_file: Optional file path or ``-`` for raw Markdown source.

        Returns:
            Process-style exit code.
        """
        replacement_frontmatter = InputPayloadReader.read_json_object(
            frontmatter_json,
            frontmatter_file,
            field_name="frontmatter",
        )
        raw_content = InputPayloadReader.read_text(
            raw,
            raw_file,
            field_name="raw",
        )

        async def operation() -> JSONValue:
            gateway = NotesHttpGateway(maintenance_command_context.build_api_client())
            return await gateway.repair_note(
                path=path,
                expected_content_hash=expected_content_hash,
                replacement_frontmatter=replacement_frontmatter,
                raw_content=raw_content,
            )

        return run_json_command(operation, error_prefix="Alexandria API error")

    @staticmethod
    def move_plan(
        moves_json: Annotated[
            str | None,
            typer.Option(
                "--moves-json",
                "--json",
                help="Inline JSON array (or @path) of {'source_path', 'destination_path', 'reason'} moves.",
            ),
        ] = None,
        moves_file: Annotated[
            str | None,
            typer.Option(
                "--moves-file",
                "--json-file",
                help="File path (or '-' for stdin) containing JSON move specifications.",
            ),
        ] = None,
        apply: Annotated[
            bool,
            typer.Option(
                "--apply",
                help="Execute moves and link rewrites instead of returning a dry-run plan.",
            ),
        ] = False,
        report_path: Annotated[
            str | None,
            typer.Option(
                "--report-path",
                help="Optional vault-relative report output path when applying moves.",
            ),
        ] = None,
        reindex: Annotated[
            bool,
            typer.Option(
                "--reindex/--no-reindex",
                help="Whether to reindex the vault after applying moves.",
            ),
        ] = True,
        verification_query: Annotated[
            str | None,
            typer.Option(
                "--verification-query",
                help="Optional post-move verification search query when applying moves.",
            ),
        ] = None,
    ) -> int:
        """Preview or apply safe vault note moves with automatic link rewriting.

        Args:
            moves_json: Optional inline JSON array or ``@path`` of move descriptors.
            moves_file: Optional file path or ``-`` for JSON move descriptors.
            apply: Execute moves when True; return dry-run move plan when False.
            report_path: Optional report output path when applying.
            reindex: Whether to reindex after applying moves.
            verification_query: Optional verification query when applying.

        Returns:
            Process-style exit code.
        """
        moves = InputPayloadReader.read_string_map_list(
            moves_json,
            moves_file,
            field_name="moves",
            required=True,
        )
        if moves is None:
            raise ValueError("One of --moves-json or --moves-file is required")

        async def operation() -> JSONValue:
            gateway = NotesHttpGateway(maintenance_command_context.build_api_client())
            return await gateway.move_plan(
                moves=moves,
                apply=apply,
                report_path=report_path,
                reindex=reindex,
                verification_query=verification_query,
            )

        return run_json_command(operation, error_prefix="Alexandria API error")

    @staticmethod
    def outcome(
        operation_kind: Annotated[
            MutationOperationKindOption,
            typer.Option(
                "--operation",
                case_sensitive=True,
                help="Fenced mutation kind (note_write, verified_upsert, or relate).",
            ),
        ] = MutationOperationKindOption.NOTE_WRITE,
        idempotency_key: Annotated[
            str | None,
            typer.Option(
                "--idempotency-key",
                help="Idempotency key supplied on the original mutation.",
            ),
        ] = None,
        mutation_id: Annotated[
            str | None,
            typer.Option(
                "--mutation-id",
                help="Direct note-write receipt identifier (note_write only).",
            ),
        ] = None,
        json_inline: Annotated[
            str | None,
            typer.Option(
                "--json",
                help="Inline JSON object (or @path) specifying mutation outcome selector.",
            ),
        ] = None,
        json_file: Annotated[
            str | None,
            typer.Option(
                "--json-file",
                help="File path (or '-' for stdin) specifying mutation outcome selector JSON.",
            ),
        ] = None,
    ) -> int:
        """Resolve one fenced mutation outcome before deciding whether to retry.

        Args:
            operation_kind: Fenced mutation kind.
            idempotency_key: Optional original mutation idempotency key.
            mutation_id: Optional direct note-write receipt id.
            json_inline: Optional inline JSON selector object or ``@path``.
            json_file: Optional file path or ``-`` for JSON selector object.

        Returns:
            Process-style exit code.
        """
        resolved_operation, resolved_key, resolved_mutation_id = (
            _resolve_outcome_arguments(
                operation=operation_kind,
                idempotency_key=idempotency_key,
                mutation_id=mutation_id,
                json_inline=json_inline,
                json_file=json_file,
            )
        )

        async def operation() -> JSONValue:
            gateway = NotesHttpGateway(maintenance_command_context.build_api_client())
            return await gateway.mutation_outcome(
                operation=resolved_operation,
                idempotency_key=resolved_key,
                mutation_id=resolved_mutation_id,
            )

        return run_json_command(operation, error_prefix="Alexandria API error")
