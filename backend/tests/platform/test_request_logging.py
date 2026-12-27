"""Request logging policy and logger-level regression tests."""

from __future__ import annotations

import logging

import pytest

from app.platform.middleware.request_logging import request_log_level


@pytest.mark.parametrize(
    ("path", "status_code", "expected_level"),
    [
        ("/other", 200, logging.DEBUG),
        ("/other", 401, logging.INFO),
        ("/other", 500, logging.ERROR),
        ("/health/live", 200, None),
        ("/health/ready", 401, logging.INFO),
        ("/health/ready", 503, logging.ERROR),
    ],
)
def test_only_passing_health_checks_are_silent(
    path: str, status_code: int, expected_level: int | None
) -> None:
    """Successes stay at debug and failures stay visible, health checks included."""
    assert request_log_level(path, status_code) == expected_level
