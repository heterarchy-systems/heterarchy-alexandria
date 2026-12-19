"""CLI package execution contract tests."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path


def test_cli_package_is_executable_from_backend_directory() -> None:
    """The repo shim should be able to run ``python -m app.cli``."""
    completed = subprocess.run(
        [sys.executable, "-m", "app.cli", "--help"],
        check=False,
        capture_output=True,
        text=True,
    )

    assert completed.returncode == 0
    assert "heterarchy-alexandria command line client" in completed.stdout
    assert "No module named app.cli.__main__" not in completed.stderr


def test_cli_help_does_not_load_the_http_client_or_rich_stack() -> None:
    """``--help`` must stay cheap: no HTTP client, settings, or rich rendering."""
    completed = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; from app.cli import main; code = main(['notes', '--help']); "
            "heavy = sorted({'httpx', 'anyio', 'rich', 'pydantic_settings'} & set(sys.modules)); "
            "print('HEAVY', heavy); raise SystemExit(code)",
        ],
        check=False,
        capture_output=True,
        text=True,
    )

    assert completed.returncode == 0
    assert "HEAVY []" in completed.stdout
    assert "Args:" not in completed.stdout


def test_repo_bin_shim_resolves_symlinks_from_external_working_directory(
    tmp_path: Path,
) -> None:
    """Symlinked ``bin/heterarchy-alexandria`` should resolve ``REPO_ROOT`` from any cwd."""
    repo_root = Path(__file__).resolve().parents[3]
    shim = repo_root / "bin" / "heterarchy-alexandria"
    symlink_dir = tmp_path / "bin"
    work_dir = tmp_path / "work"
    symlink_dir.mkdir()
    work_dir.mkdir()
    linked_cli = symlink_dir / "heterarchy-alexandria"
    linked_cli.symlink_to(shim)

    completed = subprocess.run(
        [str(linked_cli), "--help"],
        cwd=work_dir,
        check=False,
        capture_output=True,
        text=True,
    )

    assert completed.returncode == 0, completed.stderr
    assert "heterarchy-alexandria command line client" in completed.stdout
    assert "compact" in completed.stdout
    assert "notes" in completed.stdout
    assert "graph" in completed.stdout
    assert "ops" in completed.stdout
