"""M6 schema: add animation_template_previews table for DeepStrip Animate B2 previews.

Revision ID: 20261229_0006
Revises: 20261229_0005
Create Date: 2026-12-29 03:00:00+00:00
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa

revision: str = "20261229_0006"
down_revision: str | None = "20261229_0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "animation_template_previews",
        sa.Column("template_id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column("preview_key", sa.Text(), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
    )


def downgrade() -> None:
    op.drop_table("animation_template_previews")
