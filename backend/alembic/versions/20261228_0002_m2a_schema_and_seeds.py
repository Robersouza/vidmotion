"""M2a schema: templates, credit_ledger, jobs M2 fields, and template seeds.

Revision ID: 20261228_0002
Revises: 20261224_0001
Create Date: 2026-12-28 00:00:00+00:00
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from app.seeds import TEMPLATE_SEEDS

revision: str = "20261228_0002"
down_revision: str | None = "20261224_0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "templates",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True, nullable=False),
        sa.Column("slug", sa.Text(), nullable=False),
        sa.Column("name_pt", sa.Text(), nullable=False),
        sa.Column("prompt_base", sa.Text(), nullable=False),
        sa.Column("negative_prompt", sa.Text(), nullable=False),
        sa.Column("reference_video_url", sa.Text(), nullable=True),
        sa.Column(
            "duration_s",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("5"),
        ),
        sa.Column(
            "credit_cost",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("10"),
        ),
        sa.Column("audio_bed_url", sa.Text(), nullable=True),
        sa.Column(
            "is_active",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("true"),
        ),
        sa.UniqueConstraint("slug", name="templates_slug_key"),
        sa.CheckConstraint(
            "duration_s between 3 and 10",
            name="templates_duration_s_check",
        ),
    )

    op.create_table(
        "credit_ledger",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True, nullable=False),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "job_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("jobs.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("delta", sa.Integer(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
    )

    op.add_column(
        "jobs",
        sa.Column(
            "mode",
            sa.Text(),
            nullable=False,
            server_default=sa.text("'template'"),
        ),
    )
    op.add_column(
        "jobs",
        sa.Column(
            "template_id",
            sa.Integer(),
            sa.ForeignKey("templates.id"),
            nullable=True,
        ),
    )
    op.add_column("jobs", sa.Column("user_prompt", sa.Text(), nullable=True))
    op.add_column(
        "jobs",
        sa.Column(
            "source_faces",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("1"),
        ),
    )
    op.add_column("jobs", sa.Column("person_id", sa.Text(), nullable=True))
    op.add_column("jobs", sa.Column("body_desc", sa.Text(), nullable=True))
    op.add_column("jobs", sa.Column("estimated_age", sa.REAL(), nullable=True))
    op.add_column(
        "jobs",
        sa.Column("consent_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "jobs",
        sa.Column(
            "credits_held",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
    )
    op.add_column("jobs", sa.Column("result_frame_key", sa.Text(), nullable=True))
    op.add_column("jobs", sa.Column("result_video_key", sa.Text(), nullable=True))
    op.add_column(
        "jobs",
        sa.Column(
            "current_step",
            sa.Text(),
            nullable=False,
            server_default=sa.text("'uploaded'"),
        ),
    )
    op.add_column(
        "jobs",
        sa.Column(
            "steps",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
    )
    op.add_column("jobs", sa.Column("video_seed", sa.BigInteger(), nullable=True))
    op.add_column("jobs", sa.Column("compiled_prompt", sa.Text(), nullable=True))

    op.create_check_constraint(
        "jobs_mode_check",
        "jobs",
        "mode in ('template','manual')",
    )

    # Expand jobs_status_check to allow 'needs_person_choice'
    op.drop_constraint("jobs_status_check", "jobs", type_="check")
    op.create_check_constraint(
        "jobs_status_check",
        "jobs",
        "status in ('queued','running','needs_person_choice','needs_review','ready','failed')",
    )

    op.execute(
        "CREATE INDEX jobs_active_status_idx ON jobs (status) "
        "WHERE status IN ('queued','running','needs_review','needs_person_choice')"
    )

    # Seed the 5 default templates idempotently
    insert_stmt = sa.text(
        """
        INSERT INTO templates (
            slug, name_pt, prompt_base, negative_prompt,
            reference_video_url, duration_s, credit_cost, audio_bed_url, is_active
        )
        VALUES (
            :slug, :name_pt, :prompt_base, :negative_prompt,
            :reference_video_url, :duration_s, :credit_cost, :audio_bed_url, :is_active
        )
        ON CONFLICT (slug) DO NOTHING
        """
    )
    conn = op.get_bind()
    for seed in TEMPLATE_SEEDS:
        conn.execute(insert_stmt, seed)


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS jobs_active_status_idx")

    op.drop_constraint("jobs_status_check", "jobs", type_="check")
    op.create_check_constraint(
        "jobs_status_check",
        "jobs",
        "status in ('queued','running','needs_review','ready','failed')",
    )
    op.drop_constraint("jobs_mode_check", "jobs", type_="check")

    for col in (
        "compiled_prompt",
        "video_seed",
        "steps",
        "current_step",
        "result_video_key",
        "result_frame_key",
        "credits_held",
        "consent_at",
        "estimated_age",
        "body_desc",
        "person_id",
        "source_faces",
        "user_prompt",
        "template_id",
        "mode",
    ):
        op.drop_column("jobs", col)

    op.drop_table("credit_ledger")
    op.drop_table("templates")
