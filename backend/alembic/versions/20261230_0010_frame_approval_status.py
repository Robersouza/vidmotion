"""Fase G schema: add awaiting_frame_approval/cancelled job statuses and frame_reject_count.

Revision ID: 20261230_0010
Revises: 20261230_0009
Create Date: 2026-12-30 13:55:00+00:00
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa

revision: str = "20261230_0010"
down_revision: str | None = "20261230_0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "jobs",
        sa.Column(
            "frame_reject_count",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
    )
    op.drop_constraint("jobs_status_check", "jobs", type_="check")
    op.create_check_constraint(
        "jobs_status_check",
        "jobs",
        "status in ('queued','running','needs_person_choice','awaiting_frame_approval','needs_review','ready','failed','expired','cancelled')",
    )


def downgrade() -> None:
    op.drop_constraint("jobs_status_check", "jobs", type_="check")
    op.create_check_constraint(
        "jobs_status_check",
        "jobs",
        "status in ('queued','running','needs_person_choice','needs_review','ready','failed','expired')",
    )
    op.drop_column("jobs", "frame_reject_count")
