"""Fase C schema: retention_at on jobs, expires_at/expired_at on user_uploads, expired status.

Revision ID: 20261230_0008
Revises: 20261230_0007
Create Date: 2026-12-30 13:30:00+00:00
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa

revision: str = "20261230_0008"
down_revision: str | None = "20261230_0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "jobs",
        sa.Column("retention_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.alter_column("jobs", "source_key", existing_type=sa.Text(), nullable=True)

    op.drop_constraint("jobs_status_check", "jobs", type_="check")
    op.create_check_constraint(
        "jobs_status_check",
        "jobs",
        "status in ('queued','running','needs_person_choice','needs_review','ready','failed','expired')",
    )

    op.add_column(
        "user_uploads",
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "user_uploads",
        sa.Column("expired_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.alter_column("user_uploads", "object_key", existing_type=sa.Text(), nullable=True)

    # Backfill retention_at (90d) and expires_at (30d) for existing rows
    op.execute(
        "UPDATE jobs SET retention_at = created_at + interval '90 days' WHERE retention_at IS NULL;"
    )
    op.execute(
        "UPDATE user_uploads SET expires_at = created_at + interval '30 days' WHERE expires_at IS NULL;"
    )

    op.create_index("jobs_retention_at_idx", "jobs", ["retention_at"])
    op.create_index("user_uploads_expires_at_idx", "user_uploads", ["expires_at"])


def downgrade() -> None:
    op.drop_index("user_uploads_expires_at_idx", table_name="user_uploads")
    op.drop_index("jobs_retention_at_idx", table_name="jobs")
    op.drop_column("user_uploads", "expired_at")
    op.drop_column("user_uploads", "expires_at")
    op.drop_constraint("jobs_status_check", "jobs", type_="check")
    op.create_check_constraint(
        "jobs_status_check",
        "jobs",
        "status in ('queued','running','needs_person_choice','needs_review','ready','failed')",
    )
    op.drop_column("jobs", "retention_at")
