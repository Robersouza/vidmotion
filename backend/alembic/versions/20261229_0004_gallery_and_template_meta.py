"""M4 schema: template tags/badge/likes, user_uploads gallery, template_interactions.

Revision ID: 20261229_0004
Revises: 20261229_0003
Create Date: 2026-12-29 01:00:00+00:00
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "20261229_0004"
down_revision: str | None = "20261229_0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "templates",
        sa.Column(
            "tags",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
    )
    op.add_column("templates", sa.Column("badge", sa.Text(), nullable=True))
    op.add_column(
        "templates",
        sa.Column(
            "likes_count",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
    )

    op.create_table(
        "user_uploads",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("object_key", sa.Text(), unique=True, nullable=False),
        sa.Column("media_type", sa.Text(), nullable=False, server_default=sa.text("'image'")),
        sa.Column("filename", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.CheckConstraint(
            "media_type in ('image','video')",
            name="user_uploads_media_type_check",
        ),
    )
    op.execute(
        "CREATE INDEX user_uploads_user_created_idx ON user_uploads (user_id, created_at DESC)"
    )

    op.create_table(
        "template_interactions",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True, nullable=False),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "template_id",
            sa.Integer(),
            sa.ForeignKey("templates.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("liked", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("favorited", sa.Boolean(), nullable=False, server_default=sa.text("false")),
    )
    op.execute(
        "CREATE UNIQUE INDEX tpl_inter_user_tpl_idx ON template_interactions (user_id, template_id)"
    )

    # Backfill rich tags/badges on the 5 seeded templates
    conn = op.get_bind()
    updates = [
        ("missionary-pov", '["pov","missionary","classic"]', "hot"),
        ("doggy-pov", '["pov","doggy","intense"]', "popular"),
        ("lying-on-back", '["solo","soft","bed"]', None),
        ("cowgirl", '["pov","cowgirl","riding"]', "new"),
        ("masturbation", '["solo","closeup","sensual"]', None),
    ]
    for slug, tags_json, badge in updates:
        conn.execute(
            sa.text(
                "UPDATE templates SET tags = CAST(:tags AS jsonb), badge = :badge WHERE slug = :slug"
            ),
            {"slug": slug, "tags": tags_json, "badge": badge},
        )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS tpl_inter_user_tpl_idx")
    op.drop_table("template_interactions")
    op.execute("DROP INDEX IF EXISTS user_uploads_user_created_idx")
    op.drop_table("user_uploads")
    op.drop_column("templates", "likes_count")
    op.drop_column("templates", "badge")
    op.drop_column("templates", "tags")
