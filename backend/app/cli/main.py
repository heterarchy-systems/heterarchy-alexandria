"""Top-level Typer CLI entrypoint for heterarchy-alexandria."""

from __future__ import annotations

import re
import sys
from collections.abc import Sequence

import click
import typer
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


def _summary_only_help(command: click.Command) -> click.Command:
    """Drop docstring Args/Returns sections; the options list already covers them."""
    if command.help:
        command.help = re.split(
            r"\n\s*(?:Args|Returns|Raises):", command.help, maxsplit=1
        )[0].rstrip()
    if isinstance(command, click.Group):
        for subcommand in command.commands.values():
            _summary_only_help(subcommand)
    return command


def main(argv: Sequence[str] | None = None) -> int:
    """Run the heterarchy-alexandria command tree.

    Args:
        argv: Optional command arguments without the executable name.

    Returns:
        Process-style exit code.
    """
    try:
        result = _summary_only_help(get_command(app)).main(
            args=list(argv) if argv is not None else None,
            prog_name="heterarchy-alexandria",
            standalone_mode=False,
        )
        if isinstance(result, int):
            return result
    except typer.Exit as exc:
        return exc.exit_code or 0
    except click.ClickException as exc:
        exc.show(file=sys.stderr)
        return exc.exit_code
    except (ValueError, OSError) as exc:
        print(f"Alexandria CLI error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
