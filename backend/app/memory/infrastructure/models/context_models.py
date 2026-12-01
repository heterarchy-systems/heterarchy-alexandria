"""ORM models for Context Vault storage."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    JSON,
    BigInteger,
    CheckConstraint,
    Integer,
    LargeBinary,
    String,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.memory.domain.event_enum.context_enums import (
    ContextChangeKind,
)
from app.shared.infrastructure.database import Base
from app.shared.infrastructure.datetime_types import UTCDateTime


def _enum_values_sql(values: tuple[str, ...]) -> str:
    """Execute enum values sql.

    Args:
        values: Values being processed.
    """
    return ",".join(f"'{value}'" for value in values)


class ContextChangeLogORM(Base):
    """Durable, append-only Context mutation record for bounded delta reads.

    Rows deliberately carry no foreign key to ``contexts``: hard-deleted
    contexts must still surface as ``deleted`` change entries.
    """

    __tablename__ = "context_change_log"

    sequence: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    context_id: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    change_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    content_hash: Mapped[bytes] = mapped_column(LargeBinary(32), nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)

    __table_args__ = (
        CheckConstraint(
            "change_kind IN "
            f"({_enum_values_sql(tuple(item.value for item in ContextChangeKind))})",
            name="ck_context_change_log_change_kind",
        ),
    )


class ContextChangeLogMetaORM(Base):
    """Singleton high-water allocator for the Context change log.

    ``high_water_seq`` advances only inside the same transaction that inserts
    the corresponding change row, so committed sequences never precede their
    change and gaps from rolled-back transactions are acceptable.
    """

    __tablename__ = "context_change_log_meta"

    singleton_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    high_water_seq: Mapped[int] = mapped_column(BigInteger, nullable=False)

    __table_args__ = (
        CheckConstraint(
            "singleton_id = 1",
            name="ck_context_change_log_meta_singleton",
        ),
        CheckConstraint(
            "high_water_seq >= 0",
            name="ck_context_change_log_meta_non_negative",
        ),
    )


class ContextProjectionIntegritySnapshotORM(Base):
    """Latest rebuildable Obsidian-to-Context projection integrity snapshot."""

    __tablename__ = "context_projection_integrity_snapshot"

    singleton_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source_revision: Mapped[str] = mapped_column(String(255), nullable=False)
    scanned_count: Mapped[int] = mapped_column(Integer, nullable=False)
    valid_count: Mapped[int] = mapped_column(Integer, nullable=False)
    invalid_count: Mapped[int] = mapped_column(Integer, nullable=False)
    failure_counts: Mapped[dict[str, int]] = mapped_column(
        JSON,
        nullable=False,
        default=dict,
    )
    checked_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)

    __table_args__ = (
        CheckConstraint(
            "singleton_id = 1",
            name="ck_context_projection_integrity_singleton",
        ),
        CheckConstraint(
            "scanned_count >= 0 AND valid_count >= 0 AND invalid_count >= 0",
            name="ck_context_projection_integrity_non_negative_counts",
        ),
        CheckConstraint(
            "valid_count + invalid_count = scanned_count",
            name="ck_context_projection_integrity_count_balance",
        ),
    )
