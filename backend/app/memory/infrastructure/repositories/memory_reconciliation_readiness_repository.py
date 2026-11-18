"""SQLAlchemy diagnostics store for memory reconciliation readiness."""

from __future__ import annotations

from sqlalchemy import literal, select, true
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased
from sqlalchemy.sql.functions import count

from app.memory.domain.entities.memory_reconciliation_diagnostics import (
    MemoryReconciliationStoreDiagnostics,
)
from app.memory.domain.event_enum.reconciliation_enums import (
    MemoryConflictStatus,
    MemoryReconciliationStatus,
)
from app.memory.domain.repositories.reconciliation.memory_reconciliation_readiness_repository import (
    IMemoryReconciliationReadinessRepository,
)
from app.memory.infrastructure.models.reconciliation_models import (
    ContextTemporalStateORM,
    MemoryConflictSetORM,
    MemoryReconciliationPlanORM,
    MemoryReconciliationResultORM,
)


class SqlAlchemyMemoryReconciliationReadinessRepository(
    IMemoryReconciliationReadinessRepository
):
    """Read aggregate reconciliation metrics through one SQL statement."""

    def __init__(self, session: AsyncSession) -> None:
        """Bind diagnostics to the caller-owned session.

        Args:
            session: Active session used by the readiness operation.
        """
        self._session = session

    async def snapshot(self) -> MemoryReconciliationStoreDiagnostics:
        """Read all persistence counts and latest failure metadata together.

        Returns:
            Aggregate diagnostics, including zero counts for an empty store.
        """
        latest_failure_entity = aliased(
            element=MemoryReconciliationResultORM,
            alias=(
                select(MemoryReconciliationResultORM)
                .where(
                    MemoryReconciliationResultORM.status.in_(
                        (
                            MemoryReconciliationStatus.PARTIAL_APPLY.value,
                            MemoryReconciliationStatus.FAILED.value,
                        )
                    )
                )
                .order_by(MemoryReconciliationResultORM.completed_at.desc())
                .limit(1)
                .subquery(name="latest_reconciliation_failure")
            ),
        )
        # The seed keeps a complete metrics row when no failure record exists.
        seed = select(literal(1)).subquery(name="readiness_seed")
        statement = (
            select(
                select(count())
                .select_from(MemoryReconciliationPlanORM)
                .scalar_subquery(),
                select(count())
                .select_from(MemoryReconciliationPlanORM)
                .where(MemoryReconciliationPlanORM.requires_review.is_(True))
                .scalar_subquery(),
                select(count())
                .select_from(MemoryReconciliationResultORM)
                .scalar_subquery(),
                select(count())
                .select_from(MemoryReconciliationResultORM)
                .where(
                    MemoryReconciliationResultORM.status
                    == MemoryReconciliationStatus.PARTIAL_APPLY.value
                )
                .scalar_subquery(),
                select(count())
                .select_from(MemoryReconciliationResultORM)
                .where(
                    MemoryReconciliationResultORM.status
                    == MemoryReconciliationStatus.FAILED.value
                )
                .scalar_subquery(),
                select(count())
                .select_from(MemoryConflictSetORM)
                .where(MemoryConflictSetORM.status == MemoryConflictStatus.OPEN.value)
                .scalar_subquery(),
                select(count())
                .select_from(MemoryConflictSetORM)
                .where(
                    MemoryConflictSetORM.status == MemoryConflictStatus.REVIEWING.value
                )
                .scalar_subquery(),
                select(count()).select_from(ContextTemporalStateORM).scalar_subquery(),
                select(count())
                .select_from(MemoryReconciliationResultORM)
                .where(MemoryReconciliationResultORM.hard_delete_performed.is_(True))
                .scalar_subquery(),
                latest_failure_entity,
            )
            .select_from(seed)
            .outerjoin(target=latest_failure_entity, onclause=true())
        )
        result = await self._session.execute(statement)
        (
            total_plans,
            pending_review_plans,
            total_results,
            partial_apply_results,
            failed_results,
            open_conflicts,
            reviewing_conflicts,
            temporal_state_count,
            hard_delete_results,
            latest_failure,
        ) = result.tuples().one()
        return MemoryReconciliationStoreDiagnostics(
            reachable=True,
            total_plans=total_plans,
            pending_review_plans=pending_review_plans,
            total_results=total_results,
            partial_apply_results=partial_apply_results,
            failed_results=failed_results,
            open_conflicts=open_conflicts,
            reviewing_conflicts=reviewing_conflicts,
            temporal_state_count=temporal_state_count,
            hard_delete_results=hard_delete_results,
            latest_failure_code=(
                None if latest_failure is None else latest_failure.failure_code
            ),
            latest_failure_at=(
                None if latest_failure is None else latest_failure.completed_at
            ),
        )
