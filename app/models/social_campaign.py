"""Facebook / Instagram campaigns: a goal, an AI strategy, and a dated schedule of posts."""

from sqlalchemy import (
    Boolean,
    Column,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    JSON,
    String,
    Text,
)
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from app.database import Base


class SocialCampaign(Base):
    __tablename__ = "social_campaigns"
    __table_args__ = (Index("ix_social_campaigns_user_status", "user_id", "status"),)

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    name = Column(String(160), nullable=False)
    # followers | leads
    goal = Column(String(24), nullable=False, server_default="followers")
    brief = Column(Text, nullable=True)
    offer = Column(Text, nullable=True)
    audience = Column(Text, nullable=True)
    brand_voice = Column(String(255), nullable=True)
    cta_url = Column(String(1024), nullable=True)
    platforms = Column(JSON, nullable=False, default=list)  # ["facebook", "instagram"]
    start_date = Column(Date, nullable=False)
    end_date = Column(Date, nullable=False)
    timezone = Column(String(64), nullable=False, server_default="UTC")
    posts_per_week = Column(Integer, nullable=False, server_default="5")
    posting_times = Column(JSON, nullable=False, default=list)  # ["09:00", "18:00"] local
    # draft | scheduled | running | paused | completed
    status = Column(String(24), nullable=False, server_default="draft")
    # When true, generated posts wait in needs_review until approved.
    require_review = Column(Boolean, nullable=False, server_default="true")
    strategy = Column(JSON, nullable=True)  # {summary, pillars, stage_mix, positioning}
    lead_page_slug = Column(String(64), nullable=True, unique=True, index=True)
    lead_page = Column(JSON, nullable=True)  # {enabled, headline, subheadline, button_text, ...}
    approved_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    slots = relationship(
        "CampaignSlot",
        back_populates="campaign",
        cascade="all, delete-orphan",
        order_by="CampaignSlot.scheduled_at",
    )
    leads = relationship(
        "CampaignLead",
        back_populates="campaign",
        cascade="all, delete-orphan",
        order_by="CampaignLead.created_at.desc()",
    )


class CampaignSlot(Base):
    """One scheduled post in a campaign."""

    __tablename__ = "campaign_slots"
    __table_args__ = (
        Index("ix_campaign_slots_status_time", "status", "scheduled_at"),
        Index("ix_campaign_slots_campaign_time", "campaign_id", "scheduled_at"),
    )

    id = Column(Integer, primary_key=True)
    campaign_id = Column(
        Integer, ForeignKey("social_campaigns.id", ondelete="CASCADE"), nullable=False
    )
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    scheduled_at = Column(DateTime(timezone=True), nullable=False)  # UTC
    platforms = Column(JSON, nullable=False, default=list)
    # graphic | carousel | reel
    format = Column(String(24), nullable=False, server_default="graphic")
    # awareness | engagement | conversion
    stage = Column(String(24), nullable=False, server_default="awareness")
    pillar = Column(String(160), nullable=True)
    topic = Column(Text, nullable=True)
    hook = Column(Text, nullable=True)
    cta = Column(Text, nullable=True)
    caption = Column(Text, nullable=True)
    hashtags = Column(JSON, nullable=True)
    slides = Column(JSON, nullable=True)  # [{"headline": "...", "body": "..."}]
    media = Column(JSON, nullable=True)  # saved PNG filenames, one per slide
    # planned | generating | needs_review | ready | publishing | published | failed | skipped
    status = Column(String(24), nullable=False, server_default="planned")
    social_post_history_id = Column(
        Integer, ForeignKey("social_post_history.id", ondelete="SET NULL"), nullable=True
    )
    publish_results = Column(JSON, nullable=True)
    error_message = Column(Text, nullable=True)
    published_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    campaign = relationship("SocialCampaign", back_populates="slots")


class CampaignLead(Base):
    """A lead captured on a campaign's link-in-bio page."""

    __tablename__ = "campaign_leads"

    id = Column(Integer, primary_key=True)
    campaign_id = Column(
        Integer, ForeignKey("social_campaigns.id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    name = Column(String(160), nullable=True)
    email = Column(String(320), nullable=True)
    phone = Column(String(64), nullable=True)
    message = Column(Text, nullable=True)
    source = Column(String(64), nullable=True)  # utm_source, e.g. instagram
    slot_id = Column(Integer, ForeignKey("campaign_slots.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    campaign = relationship("SocialCampaign", back_populates="leads")
