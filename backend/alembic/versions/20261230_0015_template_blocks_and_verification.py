"""Prompts Catalog Phase 1: add 5-block fields, verification, and success_rate to templates.

Revision ID: 20261230_0015
Revises: 20261230_0014
Create Date: 2026-12-30 14:30:00+00:00
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa

revision: str = "20261230_0015"
down_revision: str | None = "20261230_0014"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "templates",
        sa.Column("category", sa.Text(), nullable=False, server_default=sa.text("'geral'")),
    )
    op.add_column(
        "templates",
        sa.Column("block_1", sa.Text(), nullable=False, server_default=sa.text("''")),
    )
    op.add_column(
        "templates",
        sa.Column("block_2", sa.Text(), nullable=False, server_default=sa.text("''")),
    )
    op.add_column(
        "templates",
        sa.Column("block_3", sa.Text(), nullable=False, server_default=sa.text("''")),
    )
    op.add_column(
        "templates",
        sa.Column("block_4", sa.Text(), nullable=False, server_default=sa.text("''")),
    )
    op.add_column(
        "templates",
        sa.Column("block_5", sa.Text(), nullable=False, server_default=sa.text("''")),
    )
    op.add_column(
        "templates",
        sa.Column("negative", sa.Text(), nullable=False, server_default=sa.text("''")),
    )
    op.add_column(
        "templates",
        sa.Column("negative_extra", sa.Text(), nullable=False, server_default=sa.text("''")),
    )
    op.add_column(
        "templates",
        sa.Column("verified", sa.Boolean(), nullable=False, server_default=sa.text("false")),
    )
    op.add_column(
        "templates",
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "templates",
        sa.Column("generation_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
    )
    op.add_column(
        "templates",
        sa.Column("success_rate", sa.Float(), nullable=True),
    )
    op.add_column(
        "templates",
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
    )
    op.create_index(
        "templates_public_idx",
        "templates",
        ["category", sa.text("success_rate DESC")],
        postgresql_where=sa.text("is_active AND verified"),
    )


def downgrade() -> None:
    op.drop_index("templates_public_idx", table_name="templates")
    for col in (
        "created_at",
        "success_rate",
        "generation_count",
        "verified_at",
        "verified",
        "negative_extra",
        "negative",
        "block_5",
        "block_4",
        "block_3",
        "block_2",
        "block_1",
        "category",
    ):
        op.drop_column("templates", col)
