from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

Goal = Literal["followers", "leads"]
Stage = Literal["awareness", "engagement", "conversion"]
Format = Literal["graphic", "carousel", "reel"]
Platform = Literal["facebook", "instagram"]


class CampaignAnalyzeRequest(BaseModel):
    website_url: Optional[str] = Field(default=None, max_length=1024)
    facebook_page_id: Optional[str] = Field(default=None, max_length=64)


class CampaignAnalyzeDraft(BaseModel):
    name_suggestion: Optional[str] = None
    brief: Optional[str] = None
    offer: Optional[str] = None
    audience: Optional[str] = None
    brand_voice: Optional[str] = None
    cta_url: Optional[str] = None


class CampaignAnalyzeResponse(BaseModel):
    website: Optional[dict[str, Any]] = None
    facebook: Optional[dict[str, Any]] = None
    draft: CampaignAnalyzeDraft
    source_context: str = ""
    warnings: list[str] = Field(default_factory=list)


class CampaignCreate(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    goal: Goal = "followers"
    brief: Optional[str] = Field(default=None, max_length=4000)
    offer: Optional[str] = Field(default=None, max_length=2000)
    audience: Optional[str] = Field(default=None, max_length=2000)
    brand_voice: Optional[str] = Field(default=None, max_length=255)
    cta_url: Optional[str] = Field(default=None, max_length=1024)
    website_url: Optional[str] = Field(default=None, max_length=1024)
    facebook_page_id: Optional[str] = Field(default=None, max_length=64)
    source_context: Optional[str] = Field(default=None, max_length=12000)
    platforms: list[Platform] = Field(default_factory=lambda: ["facebook", "instagram"])
    start_date: date
    end_date: date
    timezone: str = "UTC"
    posts_per_week: int = Field(default=5, ge=1, le=14)
    posting_times: Optional[list[str]] = None
    require_review: bool = True
    include_reels: bool = True


class LeadPageSettings(BaseModel):
    enabled: Optional[bool] = None
    headline: Optional[str] = Field(default=None, max_length=200)
    subheadline: Optional[str] = Field(default=None, max_length=500)
    button_text: Optional[str] = Field(default=None, max_length=40)
    collect_phone: Optional[bool] = None
    thank_you: Optional[str] = Field(default=None, max_length=300)


class CampaignUpdate(BaseModel):
    name: Optional[str] = Field(default=None, max_length=160)
    brief: Optional[str] = Field(default=None, max_length=4000)
    offer: Optional[str] = Field(default=None, max_length=2000)
    audience: Optional[str] = Field(default=None, max_length=2000)
    brand_voice: Optional[str] = Field(default=None, max_length=255)
    cta_url: Optional[str] = Field(default=None, max_length=1024)
    require_review: Optional[bool] = None
    status: Optional[Literal["draft", "scheduled", "running", "paused"]] = None
    lead_page: Optional[LeadPageSettings] = None


class Slide(BaseModel):
    headline: str = Field(max_length=120)
    body: str = Field(default="", max_length=300)


class SlotUpdate(BaseModel):
    scheduled_at: Optional[datetime] = None
    format: Optional[Format] = None
    stage: Optional[Stage] = None
    platforms: Optional[list[Platform]] = None
    pillar: Optional[str] = Field(default=None, max_length=160)
    topic: Optional[str] = Field(default=None, max_length=400)
    hook: Optional[str] = Field(default=None, max_length=300)
    cta: Optional[str] = Field(default=None, max_length=300)
    caption: Optional[str] = Field(default=None, max_length=2200)
    hashtags: Optional[list[str]] = None
    slides: Optional[list[Slide]] = None
    skip: Optional[bool] = None


class SlotCreate(BaseModel):
    scheduled_at: datetime
    format: Format = "graphic"
    stage: Stage = "engagement"
    platforms: Optional[list[Platform]] = None
    pillar: Optional[str] = Field(default=None, max_length=160)
    topic: Optional[str] = Field(default=None, max_length=400)
    hook: Optional[str] = Field(default=None, max_length=300)
    cta: Optional[str] = Field(default=None, max_length=300)


class RegenerateRequest(BaseModel):
    week_start: Optional[date] = None
    slot_ids: Optional[list[int]] = None


class SlotMediaRequest(BaseModel):
    """Attach graphics by uploading base64 images and/or picking library filenames."""

    images_base64: Optional[list[str]] = Field(default=None, max_length=10)
    filenames: Optional[list[str]] = Field(default=None, max_length=10)


class MediaLibraryItem(BaseModel):
    filename: str
    url: str
    label: str
    source: Literal["social_history", "campaign"]
    created_at: Optional[datetime] = None


class MediaLibraryResponse(BaseModel):
    items: list[MediaLibraryItem]


class SlotResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    campaign_id: int
    scheduled_at: datetime
    platforms: list[str]
    format: str
    stage: str
    pillar: Optional[str] = None
    topic: Optional[str] = None
    hook: Optional[str] = None
    cta: Optional[str] = None
    caption: Optional[str] = None
    hashtags: Optional[list[str]] = None
    slides: Optional[list[dict[str, Any]]] = None
    media_urls: list[str] = Field(default_factory=list)
    status: str
    publish_results: Optional[list[dict[str, Any]]] = None
    error_message: Optional[str] = None
    published_at: Optional[datetime] = None


class CampaignSummary(BaseModel):
    id: int
    name: str
    goal: str
    status: str
    platforms: list[str]
    start_date: date
    end_date: date
    timezone: str
    posts_per_week: int
    total_posts: int
    published_posts: int
    needs_review: int
    failed_posts: int
    leads: int
    next_post_at: Optional[datetime] = None
    created_at: Optional[datetime] = None


class CampaignListResponse(BaseModel):
    campaigns: list[CampaignSummary]


class CampaignDetail(CampaignSummary):
    brief: Optional[str] = None
    offer: Optional[str] = None
    audience: Optional[str] = None
    brand_voice: Optional[str] = None
    cta_url: Optional[str] = None
    posting_times: list[str]
    require_review: bool
    strategy: Optional[dict[str, Any]] = None
    lead_page: Optional[dict[str, Any]] = None
    lead_page_url: Optional[str] = None
    slots: list[SlotResponse]


class LeadResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: Optional[str] = None
    email: Optional[str] = None
    phone: Optional[str] = None
    message: Optional[str] = None
    source: Optional[str] = None
    slot_id: Optional[int] = None
    created_at: datetime


class LeadListResponse(BaseModel):
    leads: list[LeadResponse]


class PublicLeadPage(BaseModel):
    campaign_name: str
    headline: str
    subheadline: Optional[str] = None
    button_text: str
    collect_phone: bool
    thank_you: str


class PublicLeadSubmit(BaseModel):
    name: Optional[str] = Field(default=None, max_length=160)
    email: Optional[str] = Field(default=None, max_length=320)
    phone: Optional[str] = Field(default=None, max_length=64)
    message: Optional[str] = Field(default=None, max_length=2000)
    source: Optional[str] = Field(default=None, max_length=64)
    slot_id: Optional[int] = None
    # Honeypot: real visitors never fill this hidden field.
    website: Optional[str] = Field(default=None, max_length=200)


class CampaignCronResponse(BaseModel):
    prepared: int
    published: int
    failed: int
