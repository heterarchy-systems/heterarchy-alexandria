"""Read-only diagnostics tests for memory reconciliation readiness."""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import anyio
from sqlalchemy import event

from app.memory.domain.event_enum.context_enums import ContextScope
from app.memory.domain.event_enum.reconciliation_enums import (
    MemoryConflictStatus,
    MemoryReconciliationStatus,
)
from app.memory.infrastructure.models.reconciliation_models import (
    ContextTemporalStateORM,
    MemoryConflictSetORM,
    MemoryReconciliationPlanORM,
    MemoryReconciliationResultORM,
)
from app.memory.infrastructure.repositories.memory_reconciliation_readiness_repository import (
    SqlAlchemyMemoryReconciliationReadinessRepository,
)
from app.shared.infrastructure.database import Database

NOW = datetime(2026, 7, 25, tzinfo=UTC)


def test_sql_readiness_repository_aggregates_reconciliation_tables(
    tmp_path: Path,
) -> None:
    async def scenario() -> None:
        database = Database(
            database_url=os.environ["DATABASE_URL"],
            create_schema=True,
        )
        await database.initialize()
        try:
            async with database.session() as session:
                session.add_all(
                    [
                        MemoryReconciliationPlanORM(
                            id="plan-review",
                            candidate_id="candidate-review",
                            idempotency_key="key-review",
                            primary_decision="CONTRADICTS",
                            status=MemoryReconciliationStatus.REVIEW_REQUIRED.value,
                            requires_review=True,
                            payload={},
                            created_at=NOW,
                        ),
                        MemoryReconciliationPlanORM(
                            id="plan-failed",
                            candidate_id="candidate-failed",
                            idempotency_key="key-failed",
                            primary_decision="UNKNOWN",
                            status=MemoryReconciliationStatus.PLANNED.value,
                            requires_review=False,
                            payload={},
                            created_at=NOW,
                        ),
                        MemoryReconciliationPlanORM(
                            id="plan-partial",
                            candidate_id="candidate-partial",
                            idempotency_key="key-partial",
                            primary_decision="SUPERSEDES",
                            status=MemoryReconciliationStatus.PLANNED.value,
                            requires_review=False,
                            payload={},
                            created_at=NOW,
                        ),
                    ]
                )
                await session.flush()
                session.add_all(
                    [
                        MemoryReconciliationResultORM(
                            id="result-failed",
                            plan_id="plan-failed",
                            status=MemoryReconciliationStatus.FAILED.value,
                            failure_code="CONTEXT_WRITE_FAILED",
                            hard_delete_performed=False,
                            payload={},
                            completed_at=NOW,
                        ),
                        MemoryReconciliationResultORM(
                            id="result-partial",
                            plan_id="plan-partial",
                            status=MemoryReconciliationStatus.PARTIAL_APPLY.value,
                            failure_code="PARTIAL_APPLY",
                            hard_delete_performed=True,
                            payload={},
                            completed_at=NOW + timedelta(minutes=1),
                        ),
                        MemoryConflictSetORM(
                            id="conflict-open",
                            candidate_id="candidate-open",
                            subject_key="subject-open",
                            claim_key="claim-open",
                            scope=ContextScope.PROJECT.value,
                            status=MemoryConflictStatus.OPEN.value,
                            validity_overlap=True,
                            payload={},
                            created_at=NOW,
                            resolved_at=None,
                        ),
                        MemoryConflictSetORM(
                            id="conflict-reviewing",
                            candidate_id="candidate-reviewing",
                            subject_key="subject-reviewing",
                            claim_key="claim-reviewing",
                            scope=ContextScope.PROJECT.value,
                            status=MemoryConflictStatus.REVIEWING.value,
                            validity_overlap=True,
                            payload={},
                            created_at=NOW,
                            resolved_at=None,
                        ),
                        ContextTemporalStateORM(
                            context_id="obsidian:one",
                            recorded_at=NOW,
                            observed_at=None,
                            valid_from=None,
                            valid_to=None,
                            is_current=True,
                            payload={},
                            updated_at=NOW,
                        ),
                    ]
                )
                await session.flush()

                repository = SqlAlchemyMemoryReconciliationReadinessRepository(session)
                select_count = 0

                def count_selects(
                    _connection: object,
                    _cursor: object,
                    statement: str,
                    _parameters: object,
                    _context: object,
                    _executemany: bool,
                ) -> None:
                    nonlocal select_count
                    if statement.lstrip().casefold().startswith("select"):
                        select_count += 1

                event.listen(
                    database.engine.sync_engine,
                    "before_cursor_execute",
                    count_selects,
                )
                try:
                    snapshot = await repository.snapshot()
                finally:
                    event.remove(
                        database.engine.sync_engine,
                        "before_cursor_execute",
                        count_selects,
                    )

                assert select_count == 1, (
                    f"snapshot emitted {select_count} SELECT statements"
                )

                assert snapshot.reachable is True
                assert snapshot.total_plans == 3
                assert snapshot.pending_review_plans == 1
                assert snapshot.total_results == 2
                assert snapshot.partial_apply_results == 1
                assert snapshot.failed_results == 1
                assert snapshot.open_conflicts == 1
                assert snapshot.reviewing_conflicts == 1
                assert snapshot.temporal_state_count == 1
                assert snapshot.hard_delete_results == 1
                assert snapshot.latest_failure_code == "PARTIAL_APPLY"
                assert snapshot.latest_failure_at == NOW + timedelta(minutes=1)
        finally:
            await database.shutdown()

    anyio.run(scenario)


def test_sql_readiness_repository_returns_empty_snapshot_without_rows() -> None:
    async def scenario() -> None:
        database = Database(
            database_url=os.environ["DATABASE_URL"],
            create_schema=True,
        )
        await database.initialize()
        try:
            async with database.session() as session:
                snapshot = await SqlAlchemyMemoryReconciliationReadinessRepository(
                    session
                ).snapshot()

                assert snapshot.reachable is True
                assert snapshot.total_plans == 0
                assert snapshot.pending_review_plans == 0
                assert snapshot.total_results == 0
                assert snapshot.partial_apply_results == 0
                assert snapshot.failed_results == 0
                assert snapshot.open_conflicts == 0
                assert snapshot.reviewing_conflicts == 0
                assert snapshot.temporal_state_count == 0
                assert snapshot.hard_delete_results == 0
                assert snapshot.latest_failure_code is None
                assert snapshot.latest_failure_at is None

                session.add_all(
                    [
                        MemoryReconciliationPlanORM(
                            id="plan-dated-failure",
                            candidate_id="candidate-dated-failure",
                            idempotency_key="key-dated-failure",
                            primary_decision="UNKNOWN",
                            status=MemoryReconciliationStatus.PLANNED.value,
                            requires_review=False,
                            payload={},
                            created_at=NOW,
                        ),
                        MemoryReconciliationPlanORM(
                            id="plan-null-completed",
                            candidate_id="candidate-null-completed",
                            idempotency_key="key-null-completed",
                            primary_decision="UNKNOWN",
                            status=MemoryReconciliationStatus.PLANNED.value,
                            requires_review=False,
                            payload={},
                            created_at=NOW,
                        ),
                    ]
                )
                await session.flush()
                session.add_all(
                    [
                        MemoryReconciliationResultORM(
                            id="result-dated-failure",
                            plan_id="plan-dated-failure",
                            status=MemoryReconciliationStatus.FAILED.value,
                            failure_code="DATED_FAILURE",
                            hard_delete_performed=False,
                            payload={},
                            completed_at=NOW + timedelta(minutes=1),
                        ),
                        MemoryReconciliationResultORM(
                            id="result-null-completed",
                            plan_id="plan-null-completed",
                            status=MemoryReconciliationStatus.PARTIAL_APPLY.value,
                            failure_code="LEGACY_NULL_COMPLETED",
                            hard_delete_performed=False,
                            payload={},
                            completed_at=None,
                        ),
                    ]
                )
                await session.flush()

                snapshot = await SqlAlchemyMemoryReconciliationReadinessRepository(
                    session
                ).snapshot()

                assert snapshot.reachable is True
                assert snapshot.total_plans == 2
                assert snapshot.pending_review_plans == 0
                assert snapshot.total_results == 2
                assert snapshot.partial_apply_results == 1
                assert snapshot.failed_results == 1
                assert snapshot.open_conflicts == 0
                assert snapshot.reviewing_conflicts == 0
                assert snapshot.temporal_state_count == 0
                assert snapshot.hard_delete_results == 0
                assert snapshot.latest_failure_code == "LEGACY_NULL_COMPLETED"
                assert snapshot.latest_failure_at is None
        finally:
            await database.shutdown()

    anyio.run(scenario)
