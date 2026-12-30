"""Fase I schema: add audio_beds table for template background audio tracks.

Revision ID: 20261230_0012
Revises: 20261230_0011
Create Date: 2026-12-30 14:05:00+00:00
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa

revision: str = "20261230_0012"
down_revision: str | None = "20261230_0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "audio_beds",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True, nullable=False),
        sa.Column(
            "template_id",
            sa.Integer(),
            sa.ForeignKey("templates.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column(
            "is_active",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("true"),
        ),
    )
    op.create_index("audio_beds_template_active_idx", "audio_beds", ["template_id", "is_active"])


def downgrade() -> None:
    op.drop_index("audio_beds_template_active_idx", table_name="audio_beds")
    op.drop_table("audio_beds")
