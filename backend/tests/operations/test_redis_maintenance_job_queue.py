"""Redis Streams maintenance queue contracts."""

from __future__ import annotations

from typing import cast

import anyio
import pytest
from redis.asyncio import Redis
from tests.config_test_data import (
    maintenance_configuration as maintenance_configuration,
)

from app.operations.application.maintenance_job_queue import (
    MaintenanceQueueUnavailableError,
    MaintenanceSubmissionRateLimitError,
)
from app.operations.domain.entities.maintenance_job import (
    MaintenanceJobRequest,
    MaintenanceJobSnapshot,
)
from app.operations.domain.event_enum.maintenance_job_enums import (
    MaintenanceJobKind,
    MaintenanceJobStatus,
)
from app.operations.infrastructure.maintenance_codec.history import (
    MaintenanceAttemptHistoryCodec,
)
from app.operations.infrastructure.maintenance_codec.results import (
    MaintenanceResultCodec,
)
from app.operations.infrastructure.maintenance_codec.snapshots import (
    MaintenanceSnapshotDecoder,
)
from app.operations.infrastructure.maintenance_codec.streams import (
    RedisDeadLetterDecoder,
)
from app.operations.infrastructure.maintenance_queue.sources import (
    RedisDeadLetterReader,
)
from app.operations.infrastructure.redis_maintenance_job_queue import (
    RedisMaintenanceJobSubmitter,
    create_maintenance_worker_client,
)
from app.platform.config.redis_config import MaintenanceQueueConfig

pytestmark = pytest.mark.usefixtures("maintenance_configuration")


class _FakeRedis:
    def __init__(self) -> None:
        self.eval_response: object = ["QUEUED", "job-1", "1-0"]
        self.status_fields = _status_fields()
        self.dead_letter_entries: list[tuple[str, dict[str, str]]] = []
        self.source_entries: list[tuple[str, dict[str, str]]] = []
        self.xtrim_calls: list[tuple[str, int, bool]] = []
        self.calls: list[tuple[str, str]] = []

    async def eval(self, *_args: object) -> object:
        self.calls.append(("eval", str(_args[0])))
        return self.eval_response

    async def hgetall(self, key: str) -> dict[str, str]:
        self.calls.append(("hgetall", key))
        return dict(self.status_fields)

    async def xrevrange(
        self,
        name: str,
        *,
        max: str,
        min: str,
        count: int | None,
    ) -> list[tuple[str, dict[str, str]]]:
        entries = self.dead_letter_entries if name.endswith("dead:v1") else []
        selected = [(entry_id, dict(fields)) for entry_id, fields in reversed(entries)]
        return selected[:count] if count is not None else selected

    async def xrange(
        self,
        name: str,
        *,
        min: str,
        max: str,
    ) -> list[tuple[str, dict[str, str]]]:
        self.calls.append(("xrange", name))
        entries = (
            self.dead_letter_entries
            if name.endswith("dead:v1")
            else self.source_entries
        )
        return [
            (entry_id, dict(fields)) for entry_id, fields in entries if entry_id == min
        ]

    async def xlen(self, stream: str) -> int:
        if stream.endswith("dead:v1"):
            return len(self.dead_letter_entries)
        return len(self.source_entries)


def test_enqueue_returns_queued_snapshot() -> None:
    """A successful Lua result should resolve the persisted job snapshot."""

    async def scenario() -> MaintenanceJobSnapshot:
        fake = _FakeRedis()
        queue = _submitter(fake)
        return await queue.enqueue(_request())

    snapshot = anyio.run(scenario)

    assert snapshot.job_id == "job-1"
    assert snapshot.status is MaintenanceJobStatus.QUEUED
    assert snapshot.deduplicated is False


def test_enqueue_returns_existing_snapshot_for_deduplication() -> None:
    """A matching cooldown key should return the existing job id."""

    async def scenario() -> MaintenanceJobSnapshot:
        fake = _FakeRedis()
        fake.eval_response = ["DEDUPLICATED", "job-1", ""]
        queue = _submitter(fake)
        return await queue.enqueue(_request())

    snapshot = anyio.run(scenario)

    assert snapshot.job_id == "job-1"
    assert snapshot.deduplicated is True


def test_enqueue_exposes_retry_after_when_submission_budget_is_exceeded() -> None:
    """The API layer should receive an explicit Redis rate-limit delay."""

    async def scenario() -> None:
        fake = _FakeRedis()
        fake.eval_response = ["RATE_LIMITED", "42", ""]
        queue = _submitter(fake)
        with pytest.raises(MaintenanceSubmissionRateLimitError) as captured:
            await queue.enqueue(_request())
        assert captured.value.retry_after_seconds == 42

    anyio.run(scenario)


def test_worker_client_read_timeout_has_headroom_above_stream_block() -> None:
    """Blocking Stream reads should not race a nearly identical socket timeout."""
    client = create_maintenance_worker_client(
        MaintenanceQueueConfig.model_validate(
            {
                "SERVICE_REDIS_URL": "redis://redis:6379/0",
                "block_milliseconds": 1000,
            }
        )
    )

    assert client.connection_pool.connection_kwargs["socket_timeout"] == 10.0


def test_list_dead_letters_returns_newest_entries_bounded() -> None:
    """Dead-letter listing should decode bounded newest-first entries."""

    async def scenario() -> tuple[str, str, int]:
        fake = _FakeRedis()
        fake.dead_letter_entries = [
            _dead_letter_entry("1-0"),
            _dead_letter_entry("3-0"),
        ]
        reader = _reader(fake)
        entries = await reader.list_dead_letters(50)
        first = entries[0]
        return first.entry_id, first.job_id, first.attempts

    entry_id, job_id, attempts = anyio.run(scenario)

    assert (entry_id, job_id, attempts) == ("3-0", "job-9", 3)


def test_maintenance_codec_rejects_corrupt_enums_and_json_with_queue_unavailable_error() -> (
    None
):
    """Corrupt enum values or malformed JSON in Redis payloads raise MaintenanceQueueUnavailableError."""
    bad_status_fields = _status_fields()
    bad_status_fields["status"] = "UNKNOWN_STATUS"
    with pytest.raises(MaintenanceQueueUnavailableError):
        MaintenanceSnapshotDecoder.decode_job_snapshot(bad_status_fields)

    bad_kind_fields = _status_fields()
    bad_kind_fields["kind"] = "UNKNOWN_KIND"
    with pytest.raises(MaintenanceQueueUnavailableError):
        MaintenanceSnapshotDecoder.decode_job_snapshot(bad_kind_fields)

    _, stream_fields = _source_entry("1-0")
    stream_fields["kind"] = "UNKNOWN_KIND"
    with pytest.raises(MaintenanceQueueUnavailableError):
        RedisDeadLetterDecoder.decode_dead_letter_source_request(
            [("1-0", stream_fields)]
        )

    with pytest.raises(MaintenanceQueueUnavailableError):
        MaintenanceResultCodec.decode_embedding_result("{invalid-json")

    with pytest.raises(MaintenanceQueueUnavailableError):
        MaintenanceAttemptHistoryCodec.decode_text("{invalid-json")

    with pytest.raises(MaintenanceQueueUnavailableError):
        MaintenanceAttemptHistoryCodec.decode_attempt_history(b"\xff\xfe")

    with pytest.raises(MaintenanceQueueUnavailableError):
        MaintenanceAttemptHistoryCodec.decode_text(
            '[{"attempt":true,"status":"FAILED","occurred_at":"2026-08-03T10:00:00+00:00"}]'
        )


def _submitter(fake: _FakeRedis) -> RedisMaintenanceJobSubmitter:
    return RedisMaintenanceJobSubmitter(
        client=cast(Redis, fake),
        config=_config(),
    )


def _reader(fake: _FakeRedis) -> RedisDeadLetterReader:
    config = _config()
    submitter = _submitter(fake)
    return RedisDeadLetterReader(
        client=cast(Redis, fake), config=config, submitter=submitter
    )


def _config() -> MaintenanceQueueConfig:
    return MaintenanceQueueConfig(
        redis_url="redis://redis:6379/0",
        max_attempts=3,
    )


def _request() -> MaintenanceJobRequest:
    return MaintenanceJobRequest(
        kind=MaintenanceJobKind.EMBEDDING_REINDEX,
        requested_by="manual",
        source_id="scheduler-1",
        limit=250,
        force=False,
    )


def _status_fields() -> dict[str, str]:
    return {
        "job_id": "job-1",
        "kind": MaintenanceJobKind.EMBEDDING_REINDEX.value,
        "status": MaintenanceJobStatus.QUEUED.value,
        "requested_by": "manual",
        "source_id": "scheduler-1",
        "limit": "250",
        "force": "0",
        "attempts": "0",
        "submitted_at": "2026-08-07T00:00:00+00:00",
        "stream_id": "1-0",
        "result_json": "",
        "error_summary": "",
    }


def _dead_letter_entry(entry_id: str) -> tuple[str, dict[str, str]]:
    return (
        entry_id,
        {
            "job_id": "job-9",
            "kind": MaintenanceJobKind.EMBEDDING_REINDEX.value,
            "attempts": "3",
            "failed_at": "2026-08-07T01:00:00+00:00",
            "error_summary": "permanent",
            "source_stream_id": "1-0",
        },
    )


def _source_entry(entry_id: str) -> tuple[str, dict[str, str]]:
    return (
        entry_id,
        {
            "job_id": "job-9",
            "kind": MaintenanceJobKind.EMBEDDING_REINDEX.value,
            "requested_by": "manual",
            "source_id": "scheduler-1",
            "limit": "250",
            "force": "0",
            "submitted_at": "2026-08-07T00:00:00+00:00",
        },
    )
