"""add reel studio settings columns and reel_videos table

Revision ID: v6o7t8q9m0b1
Revises: u5n6s7p8l9a0
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "v6o7t8q9m0b1"
down_revision = "u5n6s7p8l9a0"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())

    if "user_llm_settings" in tables:
        columns = {c["name"] for c in inspector.get_columns("user_llm_settings")}
        if "reel_api_key" not in columns:
            op.add_column(
                "user_llm_settings",
                sa.Column("reel_api_key", sa.Text(), nullable=True),
            )
        if "reel_agency_id" not in columns:
            op.add_column(
                "user_llm_settings",
                sa.Column("reel_agency_id", sa.Text(), nullable=True),
            )
        if "reel_api_base_url" not in columns:
            op.add_column(
                "user_llm_settings",
                sa.Column("reel_api_base_url", sa.Text(), nullable=True),
            )

    if "reel_videos" not in tables:
        json_type = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")
        op.create_table(
            "reel_videos",
            sa.Column("id", sa.String(length=128), primary_key=True),
            sa.Column(
                "user_id",
                sa.Integer(),
                sa.ForeignKey("users.id", ondelete="CASCADE"),
                nullable=False,
                index=True,
            ),
            sa.Column("agency_id", sa.Text(), nullable=True),
            sa.Column("website_url", sa.Text(), nullable=True),
            sa.Column("title", sa.Text(), nullable=True),
            sa.Column("status", sa.String(length=32), nullable=False, server_default="queued"),
            sa.Column("error", sa.Text(), nullable=True),
            sa.Column("video_url", sa.Text(), nullable=True),
            sa.Column("design", json_type, nullable=True),
            sa.Column("publish_results", json_type, nullable=True),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
                nullable=False,
            ),
            sa.Column(
                "updated_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
                nullable=False,
            ),
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())

    if "reel_videos" in tables:
        op.drop_table("reel_videos")

    if "user_llm_settings" in tables:
        columns = {c["name"] for c in inspector.get_columns("user_llm_settings")}
        for col in ("reel_api_base_url", "reel_agency_id", "reel_api_key"):
            if col in columns:
                op.drop_column("user_llm_settings", col)
