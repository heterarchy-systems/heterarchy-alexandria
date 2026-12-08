"""Maintenance DLQ retirement payload archive store contracts."""

from __future__ import annotations

import os
import uuid

import anyio

from app.operations.infrastructure.maintenance_job_payload_store import (
    MaintenanceJobPayloadStore,
)
from app.shared.infrastructure.database import Database
from app.shared.types.extra_types import JSONValue


def test_payload_store_saves_if_absent_and_loads_retirement_archive() -> None:
    """Insert-if-absent preserves the first archive winner and loads unknown IDs as None."""

    async def scenario() -> tuple[
        bool,
        bool,
        dict[str, JSONValue] | None,
        dict[str, JSONValue] | None,
    ]:
        database = Database(
            database_url=os.environ["DATABASE_URL"],
            create_schema=True,
        )
        await database.initialize()
        payload_id = uuid.uuid4().hex
        winner_body: dict[str, JSONValue] = {
            "entry_id": "7-0",
            "retirement_reason": "first winner",
        }
        contender_body: dict[str, JSONValue] = {
            "entry_id": "7-0",
            "retirement_reason": "second contender",
        }
        try:
            async with database.request_session() as session:
                first_inserted = await MaintenanceJobPayloadStore(
                    session
                ).save_if_absent(
                    payload_id=payload_id,
                    kind="maintenance_dlq_retirement",
                    body=winner_body,
                )
            async with database.request_session() as session:
                second_inserted = await MaintenanceJobPayloadStore(
                    session
                ).save_if_absent(
                    payload_id=payload_id,
                    kind="maintenance_dlq_retirement",
                    body=contender_body,
                )
            async with database.request_session() as session:
                loaded = await MaintenanceJobPayloadStore(session).load(payload_id)
                missing = await MaintenanceJobPayloadStore(session).load("missing")
            return first_inserted, second_inserted, loaded, missing
        finally:
            await database.shutdown()

    first_inserted, second_inserted, loaded, missing = anyio.run(scenario)

    assert first_inserted is True
    assert second_inserted is False
    assert loaded == {"entry_id": "7-0", "retirement_reason": "first winner"}
    assert missing is None
