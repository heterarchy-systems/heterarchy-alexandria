"""Pending-entry lease renewal for maintenance jobs under execution."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncGenerator, Awaitable
from contextlib import asynccontextmanager
from typing import cast

from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.operations.application.maintenance_job_queue import MaintenanceJobDelivery
from app.operations.infrastructure.maintenance_consumer.policy import (
    CONSUMER_LOGGER_NAME,
    MaintenanceDeliveryLogFields,
)
from app.platform.config.redis_config import MaintenanceQueueConfig
from app.shared.types.redis_types import RedisResponse

logger = logging.getLogger(CONSUMER_LOGGER_NAME)

# Renewals per `retry_idle_seconds`; two consecutive misses stay below the reclaim age.
RENEWALS_PER_RETRY_IDLE_WINDOW = 3


class MaintenanceDeliveryLease:
    """Keep the Redis pending entry of a running job younger than the reclaim age.

    XAUTOCLAIM treats an entry idle for `retry_idle_seconds` as abandoned, so a
    job that runs longer than that must keep resetting its idle counter.
    """

    def __init__(self, client: Redis, config: MaintenanceQueueConfig) -> None:
        """Bind the Redis client and queue settings.

        Args:
            client: Async Redis client owned by the consumer.
            config: Maintenance queue stream, group and reclaim settings.
        """
        self._client = client
        self._config = config

    @asynccontextmanager
    async def hold(
        self, delivery: MaintenanceJobDelivery, consumer_name: str
    ) -> AsyncGenerator[None]:
        """Renew the pending entry for as long as the caller executes the job.

        Args:
            delivery: Claimed maintenance job under execution.
            consumer_name: Consumer that owns the pending entry.

        Yields:
            Control while a background task renews the entry.
        """
        renewal = asyncio.create_task(
            self._renew_until_cancelled(delivery, consumer_name)
        )
        try:
            yield
        finally:
            renewal.cancel()
            await asyncio.gather(renewal, return_exceptions=True)

    async def _renew_until_cancelled(
        self, delivery: MaintenanceJobDelivery, consumer_name: str
    ) -> None:
        interval = self._config.retry_idle_seconds / RENEWALS_PER_RETRY_IDLE_WINDOW
        while True:
            await asyncio.sleep(interval)
            try:
                # JUSTID resets the idle counter without raising the delivery count.
                await cast(
                    Awaitable[RedisResponse],
                    self._client.xclaim(
                        self._config.stream_name,
                        self._config.consumer_group,
                        consumer_name,
                        min_idle_time=0,
                        message_ids=[delivery.stream_id],
                        justid=True,
                    ),
                )
            except RedisError:
                logger.warning(
                    "maintenance delivery lease renewal failed",
                    extra=MaintenanceDeliveryLogFields(
                        job_id=delivery.job.job_id, stream_id=delivery.stream_id
                    ),
                    exc_info=True,
                )
