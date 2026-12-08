"""Typer commands for reading, creating, updating, and patching managed notes."""

from __future__ import annotations

from typing import Annotated

import typer

from app.cli import maintenance_command_context
from app.cli.commands.notes_maintenance_commands import NotesMaintenanceCommands
from app.cli.gateways.notes_http_gateway import NotesHttpGateway
from app.cli.input_payload_reader import InputPayloadReader
from app.cli.output import run_json_command
from app.obsidian.domain.event_enum.obsidian_enums import (
    AlexandriaNoteType,
    ObsidianContextLifecycleStatus,
    ObsidianFrontmatterMode,
    ObsidianWriteMatchBy,
)
from app.shared.types.extra_types import JSONValue


class NotesCrudCommands:
    """Typer command handlers for note read, create, and update/body-patch workflows."""

    @staticmethod
    def read(
        note_id: Annotated[
            str | None,
            typer.Option("--note-id", help="Stable note identifier to read."),
        ] = None,
        path: Annotated[
            str | None,
            typer.Option("--path", help="Vault-relative Markdown path to read."),
        ] = None,
        raw: Annotated[
            bool,
            typer.Option(
                "--raw",
                help="Read raw source bytes and hash even when frontmatter fails to parse.",
            ),
        ] = False,
    ) -> int:
        """Read one Alexandria-managed note by id or path, optionally as raw bytes.

        Args:
            note_id: Stable note identifier.
            path: Vault-relative Markdown path.
            raw: Whether to fetch raw source bytes instead of parsed fields.

        Returns:
            Process-style exit code.
        """

        async def operation() -> JSONValue:
            gateway = NotesHttpGateway(maintenance_command_context.build_api_client())
            return await gateway.read_note(note_id=note_id, path=path, raw=raw)

        return run_json_command(operation, error_prefix="Alexandria API error")

    @staticmethod
    def create(
        title: Annotated[
            str,
            typer.Option("--title", help="Human-readable note title."),
        ],
        alexandria_type: Annotated[
            AlexandriaNoteType,
            typer.Option(
                "--alexandria-type",
                "--type",
                case_sensitive=True,
                help="Managed Alexandria note classification.",
            ),
        ],
        match_by: Annotated[
            ObsidianWriteMatchBy,
            typer.Option(
                "--match-by",
                case_sensitive=True,
                help="Selector collision guard (path or note_id).",
            ),
        ] = ObsidianWriteMatchBy.PATH,
        body: Annotated[
            str | None,
            typer.Option("--body", help="Inline Markdown body without frontmatter."),
        ] = None,
        body_file: Annotated[
            str | None,
            typer.Option(
                "--body-file",
                help="UTF-8 file path (or '-' for stdin) containing Markdown body.",
            ),
        ] = None,
        note_id: Annotated[
            str | None,
            typer.Option("--note-id", help="Optional explicit note identifier."),
        ] = None,
        path: Annotated[
            str | None,
            typer.Option("--path", help="Vault-relative destination path."),
        ] = None,
        project: Annotated[
            str | None,
            typer.Option("--project", help="Optional project scope slug."),
        ] = None,
        tag: Annotated[
            list[str] | None,
            typer.Option("--tag", help="Note tag (repeatable)."),
        ] = None,
        status: Annotated[
            str,
            typer.Option("--status", help="Initial note lifecycle status."),
        ] = ObsidianContextLifecycleStatus.ACTIVE.value,
        source: Annotated[
            str,
            typer.Option("--source", help="Provenance source label."),
        ] = "cli",
        frontmatter_json: Annotated[
            str | None,
            typer.Option(
                "--frontmatter-json",
                help="Inline JSON object (or @path) of custom frontmatter fields.",
            ),
        ] = None,
        frontmatter_file: Annotated[
            str | None,
            typer.Option(
                "--frontmatter-file",
                help="File path (or '-' for stdin) containing custom frontmatter JSON.",
            ),
        ] = None,
        frontmatter_mode: Annotated[
            ObsidianFrontmatterMode,
            typer.Option(
                "--frontmatter-mode",
                case_sensitive=True,
                help="Frontmatter merge strategy (merge or replace_user_fields).",
            ),
        ] = ObsidianFrontmatterMode.MERGE,
        idempotency_key: Annotated[
            str | None,
            typer.Option(
                "--idempotency-key",
                help="Retry-stable mutation identity key.",
            ),
        ] = None,
    ) -> int:
        """Create a managed note once per request identity without echoing body bytes.

        Args:
            title: Note title.
            alexandria_type: Managed Alexandria note type.
            match_by: Exact selector collision mode.
            body: Optional inline Markdown body.
            body_file: Optional file path or ``-`` for stdin Markdown body.
            note_id: Optional explicit note identifier.
            path: Optional vault-relative path.
            project: Optional project scope slug.
            tag: Optional repeatable tags.
            status: Initial lifecycle status.
            source: Provenance source label.
            frontmatter_json: Optional inline frontmatter JSON or ``@path``.
            frontmatter_file: Optional file path or ``-`` for frontmatter JSON.
            frontmatter_mode: Frontmatter merge strategy.
            idempotency_key: Optional retry-stable key.

        Returns:
            Process-style exit code.
        """
        resolved_body = InputPayloadReader.read_text(
            body,
            body_file,
            field_name="body",
            required=True,
        )
        if resolved_body is None:
            raise ValueError("One of --body or --body-file is required")
        frontmatter = InputPayloadReader.read_json_object(
            frontmatter_json,
            frontmatter_file,
            field_name="frontmatter",
        )

        async def operation() -> JSONValue:
            gateway = NotesHttpGateway(maintenance_command_context.build_api_client())
            return await gateway.create_note(
                title=title,
                body=resolved_body,
                alexandria_type=alexandria_type,
                match_by=match_by,
                note_id=note_id,
                path=path,
                project=project,
                tags=tag,
                status=status,
                source=source,
                frontmatter=frontmatter,
                frontmatter_mode=frontmatter_mode,
                idempotency_key=idempotency_key,
            )

        return run_json_command(operation, error_prefix="Alexandria API error")

    @staticmethod
    def update(
        match_by: Annotated[
            ObsidianWriteMatchBy,
            typer.Option(
                "--match-by",
                case_sensitive=True,
                help="Exact selector mode for full note updates (path or note_id).",
            ),
        ] = ObsidianWriteMatchBy.PATH,
        note_id: Annotated[
            str | None,
            typer.Option("--note-id", help="Target note identifier."),
        ] = None,
        path: Annotated[
            str | None,
            typer.Option("--path", help="Target vault-relative Markdown path."),
        ] = None,
        expected_content_hash: Annotated[
            str | None,
            typer.Option(
                "--expected-content-hash",
                help="Current raw-source SHA-256 hash for CAS verification.",
            ),
        ] = None,
        old_text: Annotated[
            str | None,
            typer.Option(
                "--old-text",
                help="Unique exact body span to replace in place.",
            ),
        ] = None,
        new_text: Annotated[
            str | None,
            typer.Option(
                "--new-text",
                help="Replacement text for --old-text (empty string deletes span).",
            ),
        ] = None,
        replacements_json: Annotated[
            str | None,
            typer.Option(
                "--replacements-json",
                help="Inline JSON array (or @path) of {'old_text', 'new_text'} patches.",
            ),
        ] = None,
        replacements_file: Annotated[
            str | None,
            typer.Option(
                "--replacements-file",
                help="File path (or '-' for stdin) containing JSON span replacements.",
            ),
        ] = None,
        title: Annotated[
            str | None,
            typer.Option("--title", help="Updated title for full note writes."),
        ] = None,
        body: Annotated[
            str | None,
            typer.Option("--body", help="Updated Markdown body for full note writes."),
        ] = None,
        body_file: Annotated[
            str | None,
            typer.Option(
                "--body-file",
                help="UTF-8 file path (or '-' for stdin) containing updated Markdown body.",
            ),
        ] = None,
        alexandria_type: Annotated[
            AlexandriaNoteType | None,
            typer.Option(
                "--alexandria-type",
                "--type",
                case_sensitive=True,
                help="Managed note classification for full note writes.",
            ),
        ] = None,
        project: Annotated[
            str | None,
            typer.Option("--project", help="Optional updated project scope."),
        ] = None,
        tag: Annotated[
            list[str] | None,
            typer.Option("--tag", help="Updated note tag (repeatable)."),
        ] = None,
        status: Annotated[
            str | None,
            typer.Option("--status", help="Optional updated lifecycle status."),
        ] = None,
        source: Annotated[
            str | None,
            typer.Option("--source", help="Optional updated provenance source label."),
        ] = None,
        frontmatter_json: Annotated[
            str | None,
            typer.Option(
                "--frontmatter-json",
                help="Inline JSON object (or @path) of custom frontmatter fields.",
            ),
        ] = None,
        frontmatter_file: Annotated[
            str | None,
            typer.Option(
                "--frontmatter-file",
                help="File path (or '-' for stdin) containing custom frontmatter JSON.",
            ),
        ] = None,
        frontmatter_mode: Annotated[
            ObsidianFrontmatterMode,
            typer.Option(
                "--frontmatter-mode",
                case_sensitive=True,
                help="Frontmatter merge strategy for full note writes.",
            ),
        ] = ObsidianFrontmatterMode.MERGE,
        idempotency_key: Annotated[
            str | None,
            typer.Option(
                "--idempotency-key",
                help="Retry-stable mutation identity key for full note writes.",
            ),
        ] = None,
        upsert: Annotated[
            bool,
            typer.Option(
                "--upsert",
                help="Create or update instead of failing when the note is absent.",
            ),
        ] = False,
    ) -> int:
        """Patch exact body spans or perform a full note update/upsert behind CAS.

        Args:
            match_by: Selector mode for full note writes.
            note_id: Optional target note identifier.
            path: Optional target vault-relative path.
            expected_content_hash: Optional CAS content hash.
            old_text: Optional single unique body span to replace.
            new_text: Optional replacement text for ``old_text``.
            replacements_json: Optional inline JSON array or ``@path`` of patches.
            replacements_file: Optional file path or ``-`` for JSON patches.
            title: Optional updated title for full note writes.
            body: Optional inline Markdown body for full note writes.
            body_file: Optional file path or ``-`` for full Markdown body.
            alexandria_type: Optional note classification for full note writes.
            project: Optional project scope.
            tag: Optional repeatable tags.
            status: Optional lifecycle status.
            source: Optional source label.
            frontmatter_json: Optional inline frontmatter JSON or ``@path``.
            frontmatter_file: Optional file path or ``-`` for frontmatter JSON.
            frontmatter_mode: Frontmatter merge strategy.
            idempotency_key: Optional retry-stable key.
            upsert: Whether to upsert instead of update-only.

        Returns:
            Process-style exit code.
        """
        replacements = InputPayloadReader.read_string_map_list(
            replacements_json,
            replacements_file,
            field_name="replacements",
        )
        resolved_body = InputPayloadReader.read_text(
            body,
            body_file,
            field_name="body",
        )
        frontmatter = InputPayloadReader.read_json_object(
            frontmatter_json,
            frontmatter_file,
            field_name="frontmatter",
        )

        async def operation() -> JSONValue:
            gateway = NotesHttpGateway(maintenance_command_context.build_api_client())
            return await gateway.update_note(
                match_by=match_by,
                note_id=note_id,
                path=path,
                expected_content_hash=expected_content_hash,
                old_text=old_text,
                new_text=new_text,
                replacements=replacements,
                title=title,
                body=resolved_body,
                alexandria_type=alexandria_type,
                project=project,
                tags=tag,
                status=status,
                source=source,
                frontmatter=frontmatter,
                frontmatter_mode=frontmatter_mode,
                idempotency_key=idempotency_key,
                upsert=upsert,
            )

        return run_json_command(operation, error_prefix="Alexandria API error")


notes_app = typer.Typer(
    help="Read, write, patch, repair, move, and audit Alexandria-managed notes.",
    no_args_is_help=True,
    add_completion=False,
)
notes_app.command("read")(NotesCrudCommands.read)
notes_app.command("create")(NotesCrudCommands.create)
notes_app.command("update")(NotesCrudCommands.update)
notes_app.command("repair")(NotesMaintenanceCommands.repair)
notes_app.command("move-plan")(NotesMaintenanceCommands.move_plan)
notes_app.command("outcome")(NotesMaintenanceCommands.outcome)
