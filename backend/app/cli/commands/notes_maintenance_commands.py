"""Typer commands for managed note repair and safe move plans."""

from __future__ import annotations

from typing import Annotated

import typer

from app.cli import maintenance_command_context
from app.cli.gateways.notes_http_gateway import NotesMaintenanceHttpGateway
from app.cli.input_payload_reader import InputPayloadReader


class NotesMaintenanceCommands:
    """Typer command handlers for note repair and vault move plans."""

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
        """Repair note frontmatter (preserving body bytes) or full raw source behind CAS."""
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

        return maintenance_command_context.run_api_command(
            lambda client: NotesMaintenanceHttpGateway(client).repair_note(
                path=path,
                expected_content_hash=expected_content_hash,
                replacement_frontmatter=replacement_frontmatter,
                raw_content=raw_content,
            )
        )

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
        """Preview or apply safe vault note moves with automatic link rewriting."""
        moves = InputPayloadReader.read_string_map_list(
            moves_json,
            moves_file,
            field_name="moves",
        )
        if moves is None:
            raise ValueError("One of --moves-json or --moves-file is required")

        return maintenance_command_context.run_api_command(
            lambda client: NotesMaintenanceHttpGateway(client).move_plan(
                moves=moves,
                apply=apply,
                report_path=report_path,
                reindex=reindex,
                verification_query=verification_query,
            )
        )
