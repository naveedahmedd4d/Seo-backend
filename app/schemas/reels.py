from datetime import datetime
from typing import Any, List, Literal, Optional

from pydantic import BaseModel, Field


ReelStatus = Literal["queued", "processing", "done", "failed", "expired"]
ReelPublishPlatform = Literal["youtube", "instagram", "facebook"]


class ReelGenerateRequest(BaseModel):
    website_url: str = Field(..., alias="websiteUrl", min_length=3, max_length=1024)
    title: str = Field(..., min_length=1, max_length=200)
    brief: Optional[str] = Field(default=None, max_length=4000)
    tags: Optional[List[str]] = Field(
        default=None,
        description="Hashtags without #; included in design and used when publishing",
        max_length=20,
    )
    duration_seconds: Optional[int] = Field(default=None, alias="durationSeconds", ge=5, le=180)

    class Config:
        populate_by_name = True


class ReelPublishRequest(BaseModel):
    platforms: List[ReelPublishPlatform] = Field(..., min_length=1)
    caption: Optional[str] = Field(default=None, max_length=2200)
    tags: Optional[List[str]] = Field(default=None, max_length=20)
    privacy: Optional[Literal["public", "unlisted", "private"]] = "public"


class ReelPublishResult(BaseModel):
    platform: str
    ok: bool
    external_id: Optional[str] = None
    url: Optional[str] = None
    error: Optional[str] = None


class ReelVideoResponse(BaseModel):
    id: str
    status: str
    title: Optional[str] = None
    website_url: Optional[str] = None
    agency_id: Optional[str] = None
    error: Optional[str] = None
    video_url: Optional[str] = None
    tags: Optional[List[str]] = None
    design: Optional[dict[str, Any]] = None
    publish_results: Optional[List[ReelPublishResult]] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


class ReelListResponse(BaseModel):
    items: List[ReelVideoResponse]
    total: int


class ReelFormsResponse(BaseModel):
    agency_id: str
    design: dict[str, Any] = Field(default_factory=dict)
    raw: Optional[dict[str, Any]] = None
