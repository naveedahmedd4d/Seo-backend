"""add social campaigns, scheduled campaign slots and campaign leads

Revision ID: c1a2m3p4a5i6
Revises: t4u5v6w7x8y9
"""

from alembic import op
import sqlalchemy as sa


revision = "c1a2m3p4a5i6"
down_revision = "t4u5v6w7x8y9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    existing = set(sa.inspect(bind).get_table_names())

    if "social_campaigns" not in existing:
        op.create_table(
            "social_campaigns",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
            sa.Column("name", sa.String(160), nullable=False),
            sa.Column("goal", sa.String(24), nullable=False, server_default="followers"),
            sa.Column("brief", sa.Text(), nullable=True),
            sa.Column("offer", sa.Text(), nullable=True),
            sa.Column("audience", sa.Text(), nullable=True),
            sa.Column("brand_voice", sa.String(255), nullable=True),
            sa.Column("cta_url", sa.String(1024), nullable=True),
            sa.Column("platforms", sa.JSON(), nullable=False),
            sa.Column("start_date", sa.Date(), nullable=False),
            sa.Column("end_date", sa.Date(), nullable=False),
            sa.Column("timezone", sa.String(64), nullable=False, server_default="UTC"),
            sa.Column("posts_per_week", sa.Integer(), nullable=False, server_default="5"),
            sa.Column("posting_times", sa.JSON(), nullable=False),
            sa.Column("status", sa.String(24), nullable=False, server_default="draft"),
            sa.Column("require_review", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("strategy", sa.JSON(), nullable=True),
            sa.Column("lead_page_slug", sa.String(64), nullable=True),
            sa.Column("lead_page", sa.JSON(), nullable=True),
            sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        )
        op.create_index("ix_social_campaigns_user_id", "social_campaigns", ["user_id"])
        op.create_index("ix_social_campaigns_user_status", "social_campaigns", ["user_id", "status"])
        op.create_index(
            "ix_social_campaigns_lead_page_slug", "social_campaigns", ["lead_page_slug"], unique=True
        )

    if "campaign_slots" not in existing:
        op.create_table(
            "campaign_slots",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "campaign_id",
                sa.Integer(),
                sa.ForeignKey("social_campaigns.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
            sa.Column("scheduled_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("platforms", sa.JSON(), nullable=False),
            sa.Column("format", sa.String(24), nullable=False, server_default="graphic"),
            sa.Column("stage", sa.String(24), nullable=False, server_default="awareness"),
            sa.Column("pillar", sa.String(160), nullable=True),
            sa.Column("topic", sa.Text(), nullable=True),
            sa.Column("hook", sa.Text(), nullable=True),
            sa.Column("cta", sa.Text(), nullable=True),
            sa.Column("caption", sa.Text(), nullable=True),
            sa.Column("hashtags", sa.JSON(), nullable=True),
            sa.Column("slides", sa.JSON(), nullable=True),
            sa.Column("media", sa.JSON(), nullable=True),
            sa.Column("status", sa.String(24), nullable=False, server_default="planned"),
            sa.Column(
                "social_post_history_id",
                sa.Integer(),
                sa.ForeignKey("social_post_history.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("publish_results", sa.JSON(), nullable=True),
            sa.Column("error_message", sa.Text(), nullable=True),
            sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        )
        op.create_index("ix_campaign_slots_user_id", "campaign_slots", ["user_id"])
        op.create_index("ix_campaign_slots_status_time", "campaign_slots", ["status", "scheduled_at"])
        op.create_index(
            "ix_campaign_slots_campaign_time", "campaign_slots", ["campaign_id", "scheduled_at"]
        )

    if "campaign_leads" not in existing:
        op.create_table(
            "campaign_leads",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "campaign_id",
                sa.Integer(),
                sa.ForeignKey("social_campaigns.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
            sa.Column("name", sa.String(160), nullable=True),
            sa.Column("email", sa.String(320), nullable=True),
            sa.Column("phone", sa.String(64), nullable=True),
            sa.Column("message", sa.Text(), nullable=True),
            sa.Column("source", sa.String(64), nullable=True),
            sa.Column(
                "slot_id",
                sa.Integer(),
                sa.ForeignKey("campaign_slots.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        )
        op.create_index("ix_campaign_leads_campaign_id", "campaign_leads", ["campaign_id"])
        op.create_index("ix_campaign_leads_user_id", "campaign_leads", ["user_id"])


def downgrade() -> None:
    op.drop_table("campaign_leads")
    op.drop_table("campaign_slots")
    op.drop_table("social_campaigns")
