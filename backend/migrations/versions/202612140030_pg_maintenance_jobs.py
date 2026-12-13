"""Replace Redis maintenance payload staging with PostgreSQL maintenance_jobs queue.

Revision ID: 202612140030_pg_maint_jobs
Revises: 202612081200_drop_changelog
Create Date: 2026-12-14 00:30:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "202612140030_pg_maint_jobs"
down_revision: str | None = "202612081200_drop_changelog"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Drop maintenance_job_payloads and create PostgreSQL maintenance_jobs queue."""
    op.drop_table("maintenance_job_payloads")
    op.create_table(
        "maintenance_jobs",
        sa.Column("job_id", sa.String(length=36), nullable=False),
        sa.Column("kind", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("requested_by", sa.String(length=128), nullable=False),
        sa.Column("source_id", sa.String(length=255), nullable=False),
        sa.Column("dedup_key", sa.String(length=320), nullable=False),
        sa.Column("batch_limit", sa.Integer(), nullable=False),
        sa.Column("force", sa.Boolean(), nullable=False),
        sa.Column("attempt", sa.Integer(), nullable=False),
        sa.Column("max_attempts", sa.Integer(), nullable=False),
        sa.Column("available_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("lease_owner", sa.String(length=128), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "result_json",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
        ),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("job_id"),
        sa.CheckConstraint(
            "status IN ('QUEUED', 'RUNNING', 'RETRYING', 'SUCCEEDED', 'DEAD_LETTER')",
            name="ck_maintenance_jobs_status",
        ),
    )
    op.create_index(
        "ix_maintenance_jobs_status_available_at_created_at",
        "maintenance_jobs",
        ["status", "available_at", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_maintenance_jobs_dedup_key_created_at",
        "maintenance_jobs",
        ["dedup_key", "created_at"],
        unique=False,
    )


def downgrade() -> None:
    """Drop maintenance_jobs and restore maintenance_job_payloads staging table."""
    op.drop_index(
        "ix_maintenance_jobs_dedup_key_created_at",
        table_name="maintenance_jobs",
    )
    op.drop_index(
        "ix_maintenance_jobs_status_available_at_created_at",
        table_name="maintenance_jobs",
    )
    op.drop_table("maintenance_jobs")
    op.create_table(
        "maintenance_job_payloads",
        sa.Column("payload_id", sa.String(length=36), nullable=False),
        sa.Column("kind", sa.String(length=64), nullable=False),
        sa.Column("body", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("payload_id"),
    )
    op.create_index(
        "ix_maintenance_job_payloads_kind",
        "maintenance_job_payloads",
        ["kind"],
        unique=False,
    )
