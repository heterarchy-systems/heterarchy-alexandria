"""Clock skew for PostgreSQL scheduling and lease tests."""

from datetime import datetime, timedelta, tzinfo

import pytest


@pytest.fixture
def ahead_queue_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    """The submitter must agree with workers even if its host clock runs fast."""

    class FastClock:
        @staticmethod
        def now(timezone: tzinfo | None = None) -> datetime:
            return datetime.now(timezone) + timedelta(minutes=2)

    monkeypatch.setattr(
        "app.operations.infrastructure.postgres_maintenance_job_queue.datetime",
        FastClock,
    )
