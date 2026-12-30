"""Fase J schema: add jobs.discarded_key and users.plan for multi-seed selection.

Revision ID: 20261230_0013
Revises: 20261230_0012
Create Date: 2026-12-30 14:10:00+00:00
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa

revision: str = "20261230_0013"
down_revision: str | None = "20261230_0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "jobs",
        sa.Column("discarded_key", sa.Text(), nullable=True),
    )
    op.add_column(
        "users",
        sa.Column(
            "plan",
            sa.Text(),
            nullable=False,
            server_default=sa.text("'free'"),
        ),
    )


def downgrade() -> None:
    op.drop_column("users", "plan")
    op.drop_column("jobs", "discarded_key")
