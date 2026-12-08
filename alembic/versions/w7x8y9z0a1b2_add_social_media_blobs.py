"""add social_media_blobs for durable campaign/social graphics

Revision ID: w7x8y9z0a1b2
Revises: v6o7t8q9m0b1
"""

from alembic import op
import sqlalchemy as sa


revision = "w7x8y9z0a1b2"
down_revision = "v6o7t8q9m0b1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "social_media_blobs" in set(inspector.get_table_names()):
        return
    op.create_table(
        "social_media_blobs",
        sa.Column("filename", sa.String(length=80), primary_key=True),
        sa.Column("content", sa.LargeBinary(), nullable=False),
        sa.Column("content_type", sa.String(length=64), nullable=False, server_default="image/png"),
        sa.Column("byte_size", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
    )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "social_media_blobs" in set(inspector.get_table_names()):
        op.drop_table("social_media_blobs")
