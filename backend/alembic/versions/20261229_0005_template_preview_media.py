"""M5 schema: add preview_key and reference_video_key on templates for B2 media previews.

Revision ID: 20261229_0005
Revises: 20261229_0004
Create Date: 2026-12-29 02:00:00+00:00
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa

revision: str = "20261229_0005"
down_revision: str | None = "20261229_0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("templates", sa.Column("preview_key", sa.Text(), nullable=True))
    op.add_column("templates", sa.Column("reference_video_key", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("templates", "reference_video_key")
    op.drop_column("templates", "preview_key")
