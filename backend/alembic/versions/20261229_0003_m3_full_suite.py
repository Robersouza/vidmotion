"""M3 schema: expand jobs.mode for full DeepStrip + fal.ai suite and add jobs.params.

Revision ID: 20261229_0003
Revises: 20261228_0002
Create Date: 2026-12-29 00:00:00+00:00
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "20261229_0003"
down_revision: str | None = "20261228_0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "jobs",
        sa.Column(
            "params",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
    )

    op.drop_constraint("jobs_mode_check", "jobs", type_="check")
    op.create_check_constraint(
        "jobs_mode_check",
        "jobs",
        "mode in ('template','manual','undress_still','undress_video',"
        "'face_swap_photo','face_swap_video','head_swap_video','animate_photo')",
    )


def downgrade() -> None:
    op.drop_constraint("jobs_mode_check", "jobs", type_="check")
    op.create_check_constraint(
        "jobs_mode_check",
        "jobs",
        "mode in ('template','manual')",
    )
    op.drop_column("jobs", "params")
