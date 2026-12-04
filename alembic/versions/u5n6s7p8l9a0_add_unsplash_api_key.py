"""add unsplash access key to user LLM settings

Revision ID: u5n6s7p8l9a0
Revises: c1a2m3p4a5i6
"""

from alembic import op
import sqlalchemy as sa


revision = "u5n6s7p8l9a0"
down_revision = "c1a2m3p4a5i6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())
    if "user_llm_settings" not in tables:
        return
    columns = {c["name"] for c in inspector.get_columns("user_llm_settings")}
    if "unsplash_api_key" not in columns:
        op.add_column(
            "user_llm_settings",
            sa.Column("unsplash_api_key", sa.Text(), nullable=True),
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())
    if "user_llm_settings" not in tables:
        return
    columns = {c["name"] for c in inspector.get_columns("user_llm_settings")}
    if "unsplash_api_key" in columns:
        op.drop_column("user_llm_settings", "unsplash_api_key")
