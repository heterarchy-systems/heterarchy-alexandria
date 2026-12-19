"""Top-level Typer CLI entrypoint for heterarchy-alexandria."""

from __future__ import annotations

import re
import sys
from collections.abc import Sequence

import typer
from typer.exceptions import TyperException
from typer.main import get_command

from app.cli.commands import compact_app, graph_app, notes_app, ops_app
from app.cli.mcp_server_commands import mcp_app

app = typer.Typer(
    help="heterarchy-alexandria command line client.",
    no_args_is_help=True,
    add_completion=False,
    rich_markup_mode=None,
)
app.add_typer(mcp_app, name="mcp")
app.add_typer(compact_app, name="compact")
app.add_typer(notes_app, name="notes")
app.add_typer(graph_app, name="graph")
app.add_typer(ops_app, name="ops")


def _use_summary_help(typer_app: typer.Typer) -> None:
    """Show only each docstring summary; the options list already covers Args."""
    for command in typer_app.registered_commands:
        doc = command.help or (command.callback.__doc__ if command.callback else None)
        if doc:
            command.help = re.split(r"\n\s*(?:Args|Returns|Raises):", doc, maxsplit=1)[
                0
            ].strip()
    for group in typer_app.registered_groups:
        if group.typer_instance is not None:
            _use_summary_help(group.typer_instance)


_use_summary_help(app)


def main(argv: Sequence[str] | None = None) -> int:
    """Run the heterarchy-alexandria command tree.

    Args:
        argv: Optional command arguments without the executable name.

    Returns:
        Process-style exit code.
    """
    try:
        result = get_command(app).main(
            args=list(argv) if argv is not None else None,
            prog_name="heterarchy-alexandria",
            standalone_mode=False,
        )
        if isinstance(result, int):
            return result
    except typer.Exit as exc:
        return exc.exit_code or 0
    except TyperException as exc:
        print(f"Error: {exc.format_message()}", file=sys.stderr)
        return exc.exit_code
    except (ValueError, OSError) as exc:
        print(f"Alexandria CLI error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
