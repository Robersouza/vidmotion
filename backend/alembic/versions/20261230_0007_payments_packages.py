"""Fase B schema: add packages and payments tables for Mercado Pago Pix/Card billing.

Revision ID: 20261230_0007
Revises: 20261229_0006
Create Date: 2026-12-30 12:30:00+00:00
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa

revision: str = "20261230_0007"
down_revision: str | None = "20261229_0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "packages",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True, nullable=False),
        sa.Column("name_pt", sa.Text(), nullable=False),
        sa.Column("credits", sa.Integer(), nullable=False),
        sa.Column("price_cents", sa.Integer(), nullable=False),
        sa.Column(
            "is_active",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("true"),
        ),
    )

    op.create_table(
        "payments",
        sa.Column(
            "id",
            sa.Uuid(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column(
            "user_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "package_id",
            sa.Integer(),
            sa.ForeignKey("packages.id"),
            nullable=True,
        ),
        sa.Column(
            "provider",
            sa.Text(),
            nullable=False,
            server_default=sa.text("'mercadopago'"),
        ),
        sa.Column("provider_payment_id", sa.Text(), unique=True, nullable=True),
        sa.Column("amount_cents", sa.Integer(), nullable=False),
        sa.Column("credits", sa.Integer(), nullable=False),
        sa.Column(
            "status",
            sa.Text(),
            nullable=False,
            server_default=sa.text("'pending'"),
        ),
        sa.Column("idempotency_key", sa.Text(), unique=True, nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status in ('pending','approved','rejected','refunded')",
            name="payments_status_check",
        ),
    )
    op.create_index(
        "payments_user_created_idx",
        "payments",
        ["user_id", sa.text("created_at DESC")],
    )

    # Seed default credit packages (idempotent)
    op.execute(
        """
        INSERT INTO packages (name_pt, credits, price_cents, is_active)
        SELECT v.name_pt, v.credits, v.price_cents, true
        FROM (VALUES
            ('Pacote Inicial', 50, 1990),
            ('Pacote Popular', 150, 4990),
            ('Pacote Pro', 400, 9990)
        ) AS v(name_pt, credits, price_cents)
        WHERE NOT EXISTS (
            SELECT 1 FROM packages p WHERE p.name_pt = v.name_pt
        );
        """
    )


def downgrade() -> None:
    op.drop_index("payments_user_created_idx", table_name="payments")
    op.drop_table("payments")
    op.drop_table("packages")
