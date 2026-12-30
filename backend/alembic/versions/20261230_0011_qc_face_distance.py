"""Fase H schema: add face_distance column on jobs for blocking QC metrics.

Revision ID: 20261230_0011
Revises: 20261230_0010
Create Date: 2026-12-30 14:00:00+00:00
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa

revision: str = "20261230_0011"
down_revision: str | None = "20261230_0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "jobs",
        sa.Column("face_distance", sa.Float(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("jobs", "face_distance")
