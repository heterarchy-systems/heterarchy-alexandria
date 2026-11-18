#!/usr/bin/env python3
"""Fail closed on GHCR visibility, immutable tags, and release record identity."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from itertools import count
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

_OWNER = "heterarchy-systems"
_PACKAGE = "heterarchy-alexandria"
_API_BASE = os.environ.get("GITHUB_API_URL", "https://api.github.com").rstrip("/")
_NUMERIC_SEMVER = re.compile(
    r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\Z"
)
_DIGEST = re.compile(r"sha256:[0-9a-f]{64}\Z")


class GhcrApiError(RuntimeError):
    """A required GitHub package API request failed or returned invalid data."""


class GhcrMetadataPending(GhcrApiError):
    """A newly pushed tag has not appeared in package metadata yet."""


def _request_json(path: str, *, allow_not_found: bool = False) -> object | None:
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if not token:
        raise GhcrApiError("GH_TOKEN or GITHUB_TOKEN is required")
    request = Request(
        f"{_API_BASE}{path}",
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    try:
        with urlopen(request, timeout=20) as response:
            return json.load(response)
    except HTTPError as error:
        if error.code == 404 and allow_not_found:
            return None
        raise GhcrApiError(f"GitHub package API returned HTTP {error.code}") from error
    except (URLError, TimeoutError, json.JSONDecodeError) as error:
        raise GhcrApiError(f"GitHub package API request failed: {error}") from error


def _package() -> dict[str, object] | None:
    value = _request_json(
        f"/orgs/{_OWNER}/packages/container/{_PACKAGE}",
        allow_not_found=True,
    )
    if value is None:
        return None
    if not isinstance(value, dict):
        raise GhcrApiError("GitHub package metadata is not an object")
    return value


def _require_private(package: dict[str, object]) -> None:
    if package.get("visibility") != "private":
        raise GhcrApiError("GHCR package must have private visibility")


def _versions(*, allow_not_found: bool = False) -> list[dict[str, object]]:
    versions: list[dict[str, object]] = []
    for page in count(1):
        query = urlencode({"per_page": 100, "page": page})
        value = _request_json(
            f"/orgs/{_OWNER}/packages/container/{_PACKAGE}/versions?{query}",
            allow_not_found=allow_not_found and page == 1,
        )
        if value is None:
            return versions
        if not isinstance(value, list):
            raise GhcrApiError("GitHub package versions response is not an array")
        page_values: list[dict[str, object]] = []
        for entry in value:
            if not isinstance(entry, dict):
                raise GhcrApiError("GitHub package version entry is not an object")
            page_values.append(entry)
        versions.extend(page_values)
        if len(page_values) < 100:
            return versions


def _tags(version_record: dict[str, object]) -> list[str]:
    metadata = version_record.get("metadata")
    if not isinstance(metadata, dict):
        raise GhcrApiError("GitHub package version has invalid metadata")
    container = metadata.get("container")
    if not isinstance(container, dict):
        raise GhcrApiError("GitHub package version has no container metadata")
    tags = container.get("tags")
    if not isinstance(tags, list) or any(not isinstance(tag, str) for tag in tags):
        raise GhcrApiError("GitHub package version has invalid container tags")
    return tags


def _version_records_with_tag(
    versions: list[dict[str, object]], tag: str
) -> list[dict[str, object]]:
    return [record for record in versions if tag in _tags(record)]


def _preflight(version: str) -> None:
    package = _package()
    if package is None:
        print("GHCR package is absent; first private publication is permitted")
        return
    _require_private(package)
    existing = _version_records_with_tag(_versions(), version)
    if existing:
        raise GhcrApiError(f"immutable GHCR version tag already exists: {version}")
    print(f"GHCR package is private and numeric tag {version} is unused")


def _verify(version: str, digest: str) -> None:
    package = _package()
    if package is None:
        raise GhcrMetadataPending("GHCR package is not visible after publication")
    _require_private(package)
    versions = _versions(allow_not_found=True)

    version_records = _version_records_with_tag(versions, version)
    latest_records = _version_records_with_tag(versions, "latest")
    if len(version_records) != 1 or len(latest_records) != 1:
        raise GhcrMetadataPending(
            "numeric and latest tags are not both visible as unique GHCR version records"
        )
    version_record = version_records[0]
    latest_record = latest_records[0]
    if version_record.get("id") != latest_record.get("id"):
        raise GhcrMetadataPending(
            "numeric and latest tags have not converged on the same GHCR version record"
        )
    if version_record.get("name") != digest:
        raise GhcrMetadataPending("published GHCR version record digest is not visible yet")
    print(f"GHCR tags {version} and latest share private version record {version_record['id']}")


def _verify_with_retry(version: str, digest: str, attempts: int, interval: float) -> None:
    last_error: GhcrMetadataPending | None = None
    for attempt in range(1, attempts + 1):
        try:
            _verify(version, digest)
            return
        except GhcrMetadataPending as error:
            last_error = error
            if attempt < attempts:
                print(
                    f"GHCR metadata is pending (attempt {attempt}/{attempts}); "
                    f"retrying in {interval:g}s: {error}",
                    file=sys.stderr,
                )
                time.sleep(interval)
    if last_error is not None:
        raise GhcrApiError(
            f"GHCR metadata did not converge after {attempts} reads: {last_error}"
        ) from last_error


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    preflight = subparsers.add_parser("preflight")
    preflight.add_argument("--version", required=True)
    verify = subparsers.add_parser("verify")
    verify.add_argument("--version", required=True)
    verify.add_argument("--digest", required=True)
    verify.add_argument("--attempts", type=int, default=10)
    verify.add_argument("--interval-seconds", type=float, default=3)
    arguments = parser.parse_args(argv)

    if _NUMERIC_SEMVER.fullmatch(arguments.version) is None:
        parser.error("version must be numeric MAJOR.MINOR.PATCH SemVer")
    if arguments.command == "verify" and _DIGEST.fullmatch(arguments.digest) is None:
        parser.error("digest must be sha256 followed by 64 lowercase hexadecimal digits")
    if arguments.command == "verify" and arguments.attempts < 1:
        parser.error("readback attempts must be positive")
    if arguments.command == "verify" and arguments.interval_seconds < 0:
        parser.error("readback interval must not be negative")

    try:
        if arguments.command == "preflight":
            _preflight(arguments.version)
        else:
            _verify_with_retry(
                arguments.version,
                arguments.digest,
                arguments.attempts,
                arguments.interval_seconds,
            )
    except GhcrApiError as error:
        print(f"GHCR release guard failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
