"""Fase E schema: add job_metrics table for observability and cost tracking.

Revision ID: 20261230_0009
Revises: 20261230_0008
Create Date: 2026-12-30 13:45:00+00:00
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa

revision: str = "20261230_0009"
down_revision: str | None = "20261230_0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "job_metrics",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True, nullable=False),
        sa.Column(
            "job_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("jobs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("phase", sa.Text(), nullable=False),
        sa.Column("cold_start_ms", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("gpu_ms", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("provider", sa.Text(), nullable=False),
        sa.Column("outcome", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
    )
    op.create_index(
        "job_metrics_created_idx",
        "job_metrics",
        [sa.text("created_at DESC")],
    )
    op.create_index("job_metrics_job_id_idx", "job_metrics", ["job_id"])


def downgrade() -> None:
    op.drop_index("job_metrics_job_id_idx", table_name="job_metrics")
    op.drop_index("job_metrics_created_idx", table_name="job_metrics")
    op.drop_table("job_metrics")
