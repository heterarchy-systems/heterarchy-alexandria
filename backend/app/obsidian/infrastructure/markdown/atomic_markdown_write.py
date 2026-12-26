"""Race-resistant, durable writes for every file kept in the vault."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path


class AtomicMarkdownCommitUnverifiedError(OSError):
    """The canonical path was replaced but its durability was not confirmed."""


def atomic_write_markdown(path: Path, content: str) -> None:
    """Write one UTF-8 Markdown note through the durable replace sequence."""
    atomic_write_bytes(path=path, content=content.encode("utf-8"))


def atomic_write_bytes(path: Path, content: bytes) -> None:
    """Replace one file through a unique, synced, same-directory temporary file.

    Raises:
        AtomicMarkdownCommitUnverifiedError: Replacement succeeded but directory
            synchronization failed. Visible readback is not proof of durability.
    """
    create_directory_durably(path.parent)
    descriptor, temporary_name = tempfile.mkstemp(
        dir=path.parent,
        prefix=f".{path.name}.",
        suffix=".tmp",
    )
    temporary_path = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_path, path)
        try:
            sync_directory(path.parent)
        except OSError as error:
            raise AtomicMarkdownCommitUnverifiedError(
                "Canonical Markdown replacement durability is unverified"
            ) from error
    except BaseException as error:
        try:
            temporary_path.unlink(missing_ok=True)
        except OSError:
            error.add_note("Temporary Markdown cleanup also failed")
        raise


def create_directory_durably(path: Path) -> None:
    """Create a directory and sync the parent of every level that was missing."""
    missing: list[Path] = []
    while not path.exists():
        missing.append(path)
        path = path.parent
    for directory in reversed(missing):
        directory.mkdir(exist_ok=True)
        sync_directory(directory.parent)


def sync_directory(path: Path) -> None:
    """Persist the names a directory holds, such as a replaced or new entry."""
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
