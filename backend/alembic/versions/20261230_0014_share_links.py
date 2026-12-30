"""Fase L schema: add share_links table for public 30-day job sharing.

Revision ID: 20261230_0014
Revises: 20261230_0013
Create Date: 2026-12-30 14:15:00+00:00
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa

revision: str = "20261230_0014"
down_revision: str | None = "20261230_0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "share_links",
        sa.Column("token", sa.Text(), primary_key=True, nullable=False),
        sa.Column(
            "job_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("jobs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
    )
    op.create_index("share_links_job_id_idx", "share_links", ["job_id"])
    op.create_index("share_links_expires_at_idx", "share_links", ["expires_at"])


def downgrade() -> None:
    op.drop_index("share_links_expires_at_idx", table_name="share_links")
    op.drop_index("share_links_job_id_idx", table_name="share_links")
    op.drop_table("share_links")
