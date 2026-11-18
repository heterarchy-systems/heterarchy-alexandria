#!/usr/bin/env python3
"""Validate a container release tag against the backend project version."""

from __future__ import annotations

import argparse
import re
import sys
import tomllib
from pathlib import Path

_NUMERIC_SEMVER = re.compile(
    r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\Z"
)
_CONTAINER_TAG = re.compile(
    r"refs/tags/container-v(?P<version>"
    r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)"
    r")\Z"
)


def _project_version(project_file: Path) -> str:
    try:
        with project_file.open("rb") as manifest_stream:
            manifest = tomllib.load(manifest_stream)
    except (OSError, tomllib.TOMLDecodeError) as error:
        raise ValueError(f"cannot read project manifest {project_file}: {error}") from error

    project_metadata = manifest.get("project")
    if not isinstance(project_metadata, dict):
        raise ValueError(f"project manifest {project_file} must contain [project]")
    version = project_metadata.get("version")
    if not isinstance(version, str) or _NUMERIC_SEMVER.fullmatch(version) is None:
        raise ValueError("project.version must be numeric MAJOR.MINOR.PATCH SemVer")
    return version


def _release_version(*, reference: str, project_version: str) -> str:
    match = _CONTAINER_TAG.fullmatch(reference)
    if match is None:
        raise ValueError("reference must be refs/tags/container-vMAJOR.MINOR.PATCH")
    tag_version = match.group("version")
    if tag_version != project_version:
        raise ValueError(
            f"tag version {tag_version} does not match project.version {project_version}"
        )
    return tag_version


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reference", required=True)
    parser.add_argument("--project", required=True, type=Path)
    arguments = parser.parse_args(argv)

    try:
        project_version = _project_version(arguments.project)
        version = _release_version(
            reference=arguments.reference,
            project_version=project_version,
        )
    except ValueError as error:
        parser.error(str(error))

    sys.stdout.write(f"version={version}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
