"""Invalid durable checkpoints must never be treated as a fresh operation."""

import errno
import os
import stat
from dataclasses import dataclass
from pathlib import Path

import pytest
from pydantic import TypeAdapter

from app.obsidian.infrastructure.markdown.atomic_markdown_write import (
    AtomicMarkdownCommitUnverifiedError,
)
from app.obsidian.infrastructure.obsidian_checkpoint_run_store import (
    ObsidianCheckpointRunStore,
)
from app.shared.exceptions.obsidian_exceptions import (
    ObsidianCheckpointRecoveryRequiredError,
)


@dataclass(frozen=True)
class _Checkpoint:
    request_hash: str
    source_id: str


def test_missing_checkpoint_is_distinct_from_invalid_checkpoint(tmp_path: Path) -> None:
    store = ObsidianCheckpointRunStore(tmp_path)
    adapter = TypeAdapter(_Checkpoint)
    assert store.load_typed("missing", adapter) is None
    store.save("existing", {"foreign_record": "must not become fresh admission"})
    before = store.load("existing")
    with pytest.raises(ObsidianCheckpointRecoveryRequiredError) as caught:
        store.load_typed("existing", adapter)
    assert caught.value.route_detail()["retryable"] is False
    assert store.load("existing") == before


def test_structurally_valid_foreign_operation_is_rejected(tmp_path: Path) -> None:
    store = ObsidianCheckpointRunStore(tmp_path)
    adapter = TypeAdapter(_Checkpoint)
    checkpoint = _Checkpoint(request_hash="hash", source_id="source")
    store.save_typed("verified-upsert:run", checkpoint, adapter)
    assert store.load_typed("verified-upsert:run", adapter) == checkpoint
    record = store.load("verified-upsert:run")
    assert record is not None
    record["kind"] = "foreign-operation"
    store.save("verified-upsert:run", record)
    with pytest.raises(ObsidianCheckpointRecoveryRequiredError):
        store.load_typed("verified-upsert:run", adapter)
    assert store.load("verified-upsert:run") == record


@pytest.mark.parametrize("body", ["[]", "null", "{broken"])
def test_unreadable_checkpoint_fails_closed(tmp_path: Path, body: str) -> None:
    store = ObsidianCheckpointRunStore(tmp_path)
    store.save("existing", {"request_hash": "hash", "source_id": "source"})
    path = next((tmp_path / ".alexandria" / "report-bundle-runs").glob("*.json"))
    path.write_text(body)
    with pytest.raises(ObsidianCheckpointRecoveryRequiredError):
        store.load_typed("existing", TypeAdapter(_Checkpoint))
    assert path.read_text() == body


@pytest.mark.parametrize("failure_point", ["file", "directory"])
def test_fsync_failures_preserve_the_atomic_replace_boundary(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failure_point: str,
) -> None:
    store = ObsidianCheckpointRunStore(tmp_path)
    old_record = {"state": "previous"}
    new_record = {"state": "replacement"}
    store.save("same", old_record)

    checkpoint_dir = tmp_path / ".alexandria" / "report-bundle-runs"
    checkpoint_path = next(checkpoint_dir.glob("*.json"))
    old_content = checkpoint_path.read_bytes()
    original_fsync = os.fsync
    failure = OSError(errno.EIO, f"{failure_point} fsync failed")
    failed_descriptor: int | None = None
    fsync_targets: list[str] = []

    def failing_fsync(descriptor: int) -> None:
        nonlocal failed_descriptor
        descriptor_stat = os.fstat(descriptor)
        if stat.S_ISREG(descriptor_stat.st_mode):
            target = "file"
        elif checkpoint_dir.exists() and os.path.samestat(
            descriptor_stat, checkpoint_dir.stat()
        ):
            target = "directory"
        else:
            raise AssertionError("Unexpected checkpoint fsync descriptor")

        fsync_targets.append(target)
        if target == failure_point:
            failed_descriptor = descriptor
            raise failure
        original_fsync(descriptor)

    monkeypatch.setattr(os, "fsync", failing_fsync)
    with pytest.raises(OSError) as caught:
        store.save("same", new_record)

    if failure_point == "file":
        assert caught.value is failure
    else:
        assert isinstance(caught.value, AtomicMarkdownCommitUnverifiedError)
        assert caught.value.__cause__ is failure
    assert tuple(fsync_targets) == (
        ("file",) if failure_point == "file" else ("file", "directory")
    )
    assert failed_descriptor is not None
    with pytest.raises(OSError) as closed:
        os.fstat(failed_descriptor)
    assert closed.value.errno == errno.EBADF
    assert tuple(checkpoint_dir.glob("*.tmp")) == ()

    if failure_point == "file":
        assert checkpoint_path.read_bytes() == old_content
        assert store.load("same") == old_record
    else:
        assert checkpoint_path.read_bytes() != old_content
        assert store.load("same") == new_record
