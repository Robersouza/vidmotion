"""Add templates.frame_fit and jobs.source_fit

Revision ID: 20261230_0016
Revises: 20261230_0015
Create Date: 2026-12-30 17:20:00.000000
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "20261230_0016"
down_revision = "20261230_0015"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "templates",
        sa.Column("frame_fit", sa.String(length=16), nullable=False, server_default="medium"),
    )
    op.create_check_constraint(
        "templates_frame_fit_check",
        "templates",
        "frame_fit in ('full_body', 'medium', 'close')",
    )

    op.add_column(
        "jobs",
        sa.Column("source_fit", sa.String(length=16), nullable=True),
    )
    op.create_check_constraint(
        "jobs_source_fit_check",
        "jobs",
        "source_fit is null or source_fit in ('full_body', 'medium', 'close')",
    )

    # Seed frame_fit on existing templates:
    # - full body and doggy templates -> full_body
    # - seios-close and finalizacao-rosto -> close
    # - rest remain medium
    op.execute(
        """
        UPDATE templates
        SET frame_fit = 'full_body'
        WHERE slug IN ('doggy-pov', 'standing-wall', 'missionary-pov', 'cowgirl')
           OR slug LIKE '%corpo-inteiro%'
           OR slug LIKE '%de-quatro%'
           OR slug LIKE '%doggy%'
        """
    )
    op.execute(
        """
        UPDATE templates
        SET frame_fit = 'close'
        WHERE slug IN ('seios-close', 'finalizacao-rosto')
        """
    )


def downgrade() -> None:
    op.drop_constraint("jobs_source_fit_check", "jobs", type_="check")
    op.drop_column("jobs", "source_fit")
    op.drop_constraint("templates_frame_fit_check", "templates", type_="check")
    op.drop_column("templates", "frame_fit")
