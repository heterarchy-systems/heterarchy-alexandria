"""Typer commands for reading, creating, updating, and patching managed notes."""

from __future__ import annotations

from typing import Annotated

import typer

from app.cli import maintenance_command_context
from app.cli.commands.notes_maintenance_commands import NotesMaintenanceCommands
from app.cli.gateways.notes_http_gateway import NotesCrudHttpGateway
from app.cli.input_payload_reader import InputPayloadReader
from app.obsidian.domain.event_enum.obsidian_enums import (
    AlexandriaNoteType,
    ObsidianContextLifecycleStatus,
    ObsidianFrontmatterMode,
    ObsidianWriteMatchBy,
)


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
        """Read one Alexandria-managed note by id or path, optionally as raw bytes."""
        return maintenance_command_context.run_api_command(
            lambda client: NotesCrudHttpGateway(client).read_note(
                note_id=note_id,
                path=path,
                raw=raw,
            )
        )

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
    ) -> int:
        """Create a managed note without echoing body bytes."""
        resolved_body = InputPayloadReader.read_text(
            body,
            body_file,
            field_name="body",
        )
        if resolved_body is None:
            raise ValueError("One of --body or --body-file is required")
        frontmatter = InputPayloadReader.read_json_object(
            frontmatter_json,
            frontmatter_file,
            field_name="frontmatter",
        )

        return maintenance_command_context.run_api_command(
            lambda client: NotesCrudHttpGateway(client).create_note(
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
            )
        )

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
        upsert: Annotated[
            bool,
            typer.Option(
                "--upsert",
                help="Create or update instead of failing when the note is absent.",
            ),
        ] = False,
    ) -> int:
        """Patch exact body spans or perform a full note update/upsert behind CAS."""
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

        if old_text is not None or replacements is not None:
            conflicting = [
                name
                for name, value in (
                    ("title", title),
                    ("body", resolved_body),
                    ("alexandria_type", alexandria_type),
                    ("frontmatter", frontmatter),
                    ("tags", tag),
                    ("status", status),
                    ("project", project),
                    ("source", source),
                )
                if value is not None
            ]
            if conflicting:
                raise ValueError(
                    "Anchor body patch cannot be combined with full-note fields: "
                    f"{', '.join(conflicting)}"
                )
            if path is None or expected_content_hash is None:
                raise ValueError(
                    "Anchor body patch requires path and expected_content_hash"
                )
            return maintenance_command_context.run_api_command(
                lambda client: NotesCrudHttpGateway(client).patch_note_body(
                    path=path,
                    expected_content_hash=expected_content_hash,
                    old_text=old_text,
                    new_text=new_text,
                    replacements=replacements,
                )
            )
        if title is None or resolved_body is None or alexandria_type is None:
            raise ValueError(
                "Full note update/upsert requires title, body, and alexandria_type"
            )
        return maintenance_command_context.run_api_command(
            lambda client: NotesCrudHttpGateway(client).write_note_update(
                match_by=match_by,
                note_id=note_id,
                path=path,
                expected_content_hash=expected_content_hash,
                title=title,
                body=resolved_body,
                alexandria_type=alexandria_type,
                project=project,
                tags=tag,
                status=status,
                source=source,
                frontmatter=frontmatter,
                frontmatter_mode=frontmatter_mode,
                upsert=upsert,
            )
        )


notes_app = typer.Typer(
    help="Read, write, patch, repair, and move Alexandria-managed notes.",
    no_args_is_help=True,
    add_completion=False,
    rich_markup_mode=None,
)
notes_app.command("read")(NotesCrudCommands.read)
notes_app.command("create")(NotesCrudCommands.create)
notes_app.command("update")(NotesCrudCommands.update)
notes_app.command("repair")(NotesMaintenanceCommands.repair)
notes_app.command("move-plan")(NotesMaintenanceCommands.move_plan)
