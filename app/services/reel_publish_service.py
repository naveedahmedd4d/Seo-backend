"""Publish a finished Reel Studio video to YouTube / Instagram / Facebook."""

from __future__ import annotations

import logging
from typing import Any, Optional

from sqlalchemy.orm import Session

from app.models.reel_video import ReelVideo
from app.models.user import User

logger = logging.getLogger(__name__)

ALLOWED_PLATFORMS = frozenset({"youtube", "instagram", "facebook"})


async def publish_reel_video(
    db: Session,
    user: User,
    job: ReelVideo,
    *,
    platforms: list[str],
    caption: Optional[str] = None,
    tags: Optional[list[str]] = None,
    privacy: str = "public",
) -> list[dict[str, Any]]:
    from app.services.reel_studio_service import (
        format_caption_with_tags,
        normalize_tags,
        tags_from_design,
    )

    if job.status != "done" or not job.video_url:
        raise ValueError("Reel is not ready to publish yet")

    selected = []
    for raw in platforms:
        key = str(raw).strip().lower()
        if key in ALLOWED_PLATFORMS and key not in selected:
            selected.append(key)
    if not selected:
        raise ValueError("Pick at least one platform: youtube, instagram, or facebook")

    resolved_tags = normalize_tags(tags) or tags_from_design(
        job.design if isinstance(job.design, dict) else None
    )
    text = format_caption_with_tags(caption or job.title or "", resolved_tags)
    results: list[dict[str, Any]] = []

    for platform in selected:
        try:
            if platform == "instagram":
                result = await _publish_instagram(db, user.id, job.video_url, text)
            elif platform == "facebook":
                result = await _publish_facebook(db, user.id, job.video_url, text)
            else:
                result = await _publish_youtube(
                    db,
                    user.id,
                    job.video_url,
                    title=job.title or "Shorts",
                    caption=text,
                    tags=resolved_tags,
                    privacy=privacy,
                )
            results.append(result)
        except Exception as exc:
            logger.exception("Reel publish failed platform=%s reel=%s", platform, job.id)
            results.append(
                {
                    "platform": platform,
                    "ok": False,
                    "external_id": None,
                    "url": None,
                    "error": str(exc)[:500],
                }
            )

    job.publish_results = results
    db.add(job)
    db.commit()
    db.refresh(job)
    return results


async def _publish_instagram(db: Session, user_id: int, video_url: str, caption: str) -> dict[str, Any]:
    from app.services.instagram_service import (
        get_valid_instagram_context,
        publish_instagram_reel,
    )

    ig_user_id, access_token, _username, api_source = await get_valid_instagram_context(db, user_id)
    payload = await publish_instagram_reel(
        ig_user_id,
        access_token,
        video_url=video_url,
        caption=caption,
        api_source=api_source,
    )
    media_id = str(payload.get("id") or "")
    return {
        "platform": "instagram",
        "ok": True,
        "external_id": media_id or None,
        "url": f"https://www.instagram.com/reel/{media_id}/" if media_id else None,
        "error": None,
    }


async def _publish_facebook(db: Session, user_id: int, video_url: str, caption: str) -> dict[str, Any]:
    from app.services.facebook_service import (
        get_valid_facebook_page_context,
        publish_page_reel_or_video,
    )

    page_id, _page_name, page_token = await get_valid_facebook_page_context(db, user_id)
    payload = await publish_page_reel_or_video(
        page_token,
        page_id=page_id,
        video_url=video_url,
        description=caption,
    )
    video_id = str(payload.get("id") or payload.get("video_id") or "")
    return {
        "platform": "facebook",
        "ok": True,
        "external_id": video_id or None,
        "url": f"https://www.facebook.com/{video_id}" if video_id else None,
        "error": None,
    }


async def _publish_youtube(
    db: Session,
    user_id: int,
    video_url: str,
    *,
    title: str,
    caption: str,
    tags: Optional[list[str]] = None,
    privacy: str,
) -> dict[str, Any]:
    from app.services.youtube_service import publish_youtube_short

    payload = await publish_youtube_short(
        db,
        user_id,
        video_url=video_url,
        title=title,
        description=caption,
        tags=tags,
        privacy_status=privacy,
    )
    video_id = str(payload.get("id") or "")
    return {
        "platform": "youtube",
        "ok": True,
        "external_id": video_id or None,
        "url": f"https://www.youtube.com/shorts/{video_id}" if video_id else None,
        "error": None,
    }
