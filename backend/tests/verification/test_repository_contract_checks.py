"""Exercise repository contract checks without a provisioned agent bundle."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

VERIFICATION_DIRECTORY = Path(__file__).resolve().parents[2] / "scripts/verification"


@pytest.fixture
def checkout(tmp_path: Path) -> Path:
    shutil.copytree(
        VERIFICATION_DIRECTORY,
        tmp_path / "backend/scripts/verification",
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    source = tmp_path / "backend/app"
    source.mkdir()
    (source / "example.py").write_text(
        "def identity(value: str) -> str:\n    return value\n", encoding="utf-8"
    )
    return tmp_path


def run_checks(
    checkout: Path, cwd: Path | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            str(checkout / "backend/scripts/verification/verify_contracts.py"),
        ],
        cwd=cwd or checkout,
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.parametrize(
    ("source", "diagnostic"),
    [
        (
            "def missing_annotation(value):\n    return value\n",
            "has no return annotation",
        ),
        ("value = getattr(object(), 'name')\n", "is forbidden in production Python"),
        (
            "import time\nasync def pause() -> None:\n    time.sleep(1)\n",
            "time.sleep() blocks the event loop",
        ),
        ("from pydantic.v1 import BaseModel\n", "pydantic.v1 compatibility import"),
        (
            "from fastapi.responses import ORJSONResponse\n",
            "deprecated FastAPI ORJSONResponse",
        ),
        (
            "from dependency_injector import providers\nvalue = providers.Singleton(Session)\n",
            "session-like object configured as DI Singleton",
        ),
    ],
)
def test_checks_still_reject_production_violations(
    checkout: Path, source: str, diagnostic: str
) -> None:
    (checkout / "backend/app/example.py").write_text(source, encoding="utf-8")
    result = run_checks(checkout)
    assert result.returncode != 0
    assert diagnostic in result.stdout
