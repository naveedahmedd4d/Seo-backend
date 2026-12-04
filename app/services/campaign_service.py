"""Campaigns: create with strategy + schedule, prepare post content, publish when due."""

from __future__ import annotations

import logging
import secrets
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from typing import Any, Iterable, Optional
from urllib.parse import urlencode

from sqlalchemy import update
from sqlalchemy.orm import Session

from app.config import settings
from app.models.social_account import SocialAccount
from app.models.social_campaign import CampaignLead, CampaignSlot, SocialCampaign
from app.models.social_post_history import SocialPostHistory
from app.models.user import User
from app.schemas.social_post import SocialPostPublishResultItem
from app.services import campaign_planner as planner

logger = logging.getLogger(__name__)

ACTIVE_CAMPAIGN_STATUSES = ("scheduled", "running")
EDITABLE_SLOT_STATUSES = ("planned", "needs_review", "ready", "failed")
OPEN_SLOT_STATUSES = ("planned", "generating", "needs_review", "ready", "publishing")
# Content is generated this far ahead of the slot time, so it can be reviewed.
PREPARE_AHEAD = timedelta(hours=48)
MAX_PREPARE_PER_TICK = 4
MAX_PUBLISH_PER_TICK = 6
STALE_WORK = timedelta(minutes=30)


class CampaignError(ValueError):
    """User-facing validation error."""


def as_utc(value: Optional[datetime]) -> Optional[datetime]:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _brief(campaign: SocialCampaign) -> planner.CampaignBrief:
    return planner.CampaignBrief(
        name=campaign.name,
        goal=campaign.goal,
        brief=campaign.brief or "",
        offer=campaign.offer or "",
        audience=campaign.audience or "",
        brand_voice=campaign.brand_voice or "",
        platforms=list(campaign.platforms or planner.CAMPAIGN_PLATFORMS),
    )


def _clean_platforms(values: Optional[Iterable[str]]) -> list[str]:
    cleaned = []
    for value in values or []:
        key = str(value).strip().lower()
        if key in planner.CAMPAIGN_PLATFORMS and key not in cleaned:
            cleaned.append(key)
    if not cleaned:
        raise CampaignError("Pick at least one platform: facebook or instagram")
    return cleaned


def _new_slug(db: Session) -> str:
    for _ in range(10):
        slug = secrets.token_urlsafe(6).replace("_", "").replace("-", "").lower()[:8]
        if slug and not db.query(SocialCampaign).filter(SocialCampaign.lead_page_slug == slug).first():
            return slug
    return secrets.token_hex(6)


def default_lead_page(campaign: SocialCampaign) -> dict[str, Any]:
    return {
        "enabled": True,
        "headline": campaign.offer or campaign.name,
        "subheadline": "Leave your details and we will get back to you within one business day.",
        "button_text": "Send",
        "collect_phone": False,
        "thank_you": "Thanks! We will be in touch soon.",
    }


def lead_page_url(campaign: SocialCampaign, *, source: Optional[str] = None, slot_id: Optional[int] = None) -> Optional[str]:
    if not campaign.lead_page_slug:
        return None
    base = (settings.frontend_url or "").rstrip("/")
    if not base:
        return None
    params = {}
    if source:
        params["utm_source"] = source
    if slot_id:
        params["s"] = str(slot_id)
    query = f"?{urlencode(params)}" if params else ""
    return f"{base}/l/{campaign.lead_page_slug}{query}"


def _lead_page_enabled(campaign: SocialCampaign) -> bool:
    page = campaign.lead_page if isinstance(campaign.lead_page, dict) else {}
    return bool(campaign.lead_page_slug and page.get("enabled", True))


async def _with_llm(db: Session, user_id: int, coro_factory):
    from app.services.llm_settings_service import resolve_llm_credentials
    from app.services.openrouter_service import reset_llm_context, set_llm_context

    try:
        creds = resolve_llm_credentials(db, user_id)
    except Exception as exc:
        logger.info("Campaign LLM credentials unavailable for user %s: %s", user_id, exc)
        creds = None
    token = set_llm_context(creds)
    try:
        return await coro_factory()
    finally:
        reset_llm_context(token)


# ---------------------------------------------------------------- create / edit


async def create_campaign(db: Session, user: User, data: dict[str, Any], *, now: Optional[datetime] = None) -> SocialCampaign:
    goal = str(data.get("goal") or "followers").lower()
    if goal not in planner.GOALS:
        raise CampaignError("Goal must be followers or leads")
    name = str(data.get("name") or "").strip()
    if not name:
        raise CampaignError("Campaign name is required")
    start_date: date = data["start_date"]
    end_date: date = data["end_date"]
    tz_name = str(data.get("timezone") or "UTC")
    planner.resolve_zone(tz_name)
    posts_per_week = int(data.get("posts_per_week") or 5)
    if not 1 <= posts_per_week <= planner.MAX_POSTS_PER_WEEK:
        raise CampaignError(f"Posts per week must be between 1 and {planner.MAX_POSTS_PER_WEEK}")
    try:
        posting_times = planner.normalize_posting_times(data.get("posting_times"))
        slots = planner.plan_slots(
            start_date=start_date,
            end_date=end_date,
            posts_per_week=posts_per_week,
            posting_times=posting_times,
            tz_name=tz_name,
            goal=goal,
            now=now,
        )
    except ValueError as exc:
        raise CampaignError(str(exc)) from exc
    if not slots:
        raise CampaignError("No post times fall inside these dates. Pick a later end date.")

    campaign = SocialCampaign(
        user_id=user.id,
        name=name[:160],
        goal=goal,
        brief=(data.get("brief") or "").strip() or None,
        offer=(data.get("offer") or "").strip() or None,
        audience=(data.get("audience") or "").strip() or None,
        brand_voice=(data.get("brand_voice") or "").strip()[:255] or None,
        cta_url=(data.get("cta_url") or "").strip() or None,
        platforms=_clean_platforms(data.get("platforms") or planner.CAMPAIGN_PLATFORMS),
        start_date=start_date,
        end_date=end_date,
        timezone=tz_name,
        posts_per_week=posts_per_week,
        posting_times=posting_times,
        require_review=bool(data.get("require_review", True)),
        status="draft",
    )
    campaign.lead_page_slug = _new_slug(db)
    campaign.lead_page = default_lead_page(campaign)

    brief = _brief(campaign)
    strategy = await _with_llm(db, user.id, lambda: planner.generate_strategy_and_ideas(brief, slots))
    campaign.strategy = strategy
    db.add(campaign)
    db.flush()
    for slot in slots:
        db.add(
            CampaignSlot(
                campaign_id=campaign.id,
                user_id=user.id,
                scheduled_at=slot.scheduled_at,
                platforms=list(campaign.platforms),
                format=slot.format,
                stage=slot.stage,
                pillar=slot.pillar,
                topic=slot.topic,
                hook=slot.hook,
                cta=slot.cta,
                status="planned",
            )
        )
    db.commit()
    db.refresh(campaign)
    return campaign


def get_campaign(db: Session, user_id: int, campaign_id: int) -> SocialCampaign:
    row = (
        db.query(SocialCampaign)
        .filter(SocialCampaign.id == campaign_id, SocialCampaign.user_id == user_id)
        .first()
    )
    if not row:
        raise LookupError("Campaign not found")
    return row


def get_slot(db: Session, user_id: int, slot_id: int) -> CampaignSlot:
    row = (
        db.query(CampaignSlot)
        .filter(CampaignSlot.id == slot_id, CampaignSlot.user_id == user_id)
        .first()
    )
    if not row:
        raise LookupError("Post not found")
    return row


def list_campaigns(db: Session, user_id: int) -> list[SocialCampaign]:
    return (
        db.query(SocialCampaign)
        .filter(SocialCampaign.user_id == user_id)
        .order_by(SocialCampaign.created_at.desc(), SocialCampaign.id.desc())
        .all()
    )


def refresh_stage_mix(campaign: SocialCampaign) -> None:
    strategy = dict(campaign.strategy or {})
    stages = [s.stage for s in campaign.slots if s.status != "skipped"]
    strategy["stage_mix"] = planner.stage_mix_summary(stages)
    campaign.strategy = strategy


def update_campaign(db: Session, campaign: SocialCampaign, data: dict[str, Any]) -> SocialCampaign:
    for key in ("name", "brief", "offer", "audience", "brand_voice", "cta_url"):
        if key in data and data[key] is not None:
            value = str(data[key]).strip()
            if key == "name" and not value:
                raise CampaignError("Campaign name is required")
            setattr(campaign, key, value or None)
    if data.get("require_review") is not None:
        campaign.require_review = bool(data["require_review"])
    if data.get("lead_page") is not None:
        page = dict(campaign.lead_page or default_lead_page(campaign))
        for key in ("enabled", "headline", "subheadline", "button_text", "collect_phone", "thank_you"):
            if key in data["lead_page"] and data["lead_page"][key] is not None:
                page[key] = data["lead_page"][key]
        campaign.lead_page = page
        if not campaign.lead_page_slug:
            campaign.lead_page_slug = _new_slug(db)
    if data.get("status") is not None:
        set_campaign_status(campaign, str(data["status"]))
    db.commit()
    db.refresh(campaign)
    return campaign


def set_campaign_status(campaign: SocialCampaign, target: str) -> None:
    current = campaign.status
    allowed = {
        "draft": {"scheduled"},
        "scheduled": {"paused", "draft"},
        "running": {"paused"},
        "paused": {"scheduled", "running"},
        "completed": set(),
    }
    if target == current:
        return
    if target not in allowed.get(current, set()):
        raise CampaignError(f"Cannot change a {current} campaign to {target}")
    if target == "scheduled":
        if not any(s.status in OPEN_SLOT_STATUSES for s in campaign.slots):
            raise CampaignError("This campaign has no posts left to schedule")
        if current == "paused" and any(s.status == "published" for s in campaign.slots):
            target = "running"
        campaign.approved_at = campaign.approved_at or datetime.now(timezone.utc)
    campaign.status = target


def _ensure_slot_editable(slot: CampaignSlot) -> None:
    if slot.status not in EDITABLE_SLOT_STATUSES and slot.status != "skipped":
        raise CampaignError(f"A {slot.status} post can no longer be edited")


CONTENT_FIELDS = ("topic", "hook", "cta", "pillar")


def update_slot(db: Session, slot: CampaignSlot, data: dict[str, Any], *, now: Optional[datetime] = None) -> CampaignSlot:
    _ensure_slot_editable(slot)
    now = now or datetime.now(timezone.utc)
    content_changed = False
    if data.get("scheduled_at") is not None:
        when = as_utc(data["scheduled_at"])
        if when < now:
            raise CampaignError("Pick a time in the future")
        slot.scheduled_at = when
    if data.get("format") is not None:
        if data["format"] not in planner.FORMATS:
            raise CampaignError("Format must be graphic or carousel")
        content_changed = content_changed or data["format"] != slot.format
        slot.format = data["format"]
    if data.get("stage") is not None:
        if data["stage"] not in planner.STAGES:
            raise CampaignError("Unknown funnel stage")
        slot.stage = data["stage"]
    if data.get("platforms") is not None:
        slot.platforms = _clean_platforms(data["platforms"])
    for key in CONTENT_FIELDS:
        if key in data and data[key] is not None:
            value = str(data[key]).strip() or None
            if value != getattr(slot, key):
                content_changed = True
            setattr(slot, key, value)
    if data.get("caption") is not None:
        slot.caption = str(data["caption"]).strip()[:2200] or None
    if data.get("hashtags") is not None:
        slot.hashtags = planner._clean_hashtags(data["hashtags"])
    if data.get("slides") is not None:
        slides = [
            {"headline": str(s.get("headline") or "").strip()[:120], "body": str(s.get("body") or "").strip()[:300]}
            for s in data["slides"]
            if isinstance(s, dict) and str(s.get("headline") or "").strip()
        ]
        if slides != (slot.slides or []):
            slot.slides = slides[:10] or None
            slot.media = None  # images must be re-rendered from the new text
            if slot.status in ("needs_review", "ready"):
                slot.status = "planned"
    if data.get("skip") is True:
        slot.status = "skipped"
    elif data.get("skip") is False and slot.status == "skipped":
        slot.status = "planned"
    if content_changed and slot.status in ("needs_review", "ready", "failed"):
        # The idea changed: drop the generated post so it is written again.
        slot.caption = None if data.get("caption") is None else slot.caption
        slot.slides = None
        slot.media = None
        slot.status = "planned"
    elif slot.status == "failed" and data:
        slot.status = "ready" if slot.media else "planned"
        slot.error_message = None
    refresh_stage_mix(slot.campaign)
    db.commit()
    db.refresh(slot)
    return slot


def add_slot(db: Session, campaign: SocialCampaign, data: dict[str, Any], *, now: Optional[datetime] = None) -> CampaignSlot:
    now = now or datetime.now(timezone.utc)
    when = as_utc(data["scheduled_at"])
    if when < now:
        raise CampaignError("Pick a time in the future")
    stage = data.get("stage") or "engagement"
    fmt = data.get("format") or "graphic"
    if stage not in planner.STAGES or fmt not in planner.FORMATS:
        raise CampaignError("Unknown stage or format")
    slot = CampaignSlot(
        campaign_id=campaign.id,
        user_id=campaign.user_id,
        scheduled_at=when,
        platforms=_clean_platforms(data.get("platforms") or campaign.platforms),
        format=fmt,
        stage=stage,
        pillar=(data.get("pillar") or "").strip() or None,
        topic=(data.get("topic") or "").strip() or None,
        hook=(data.get("hook") or "").strip() or None,
        cta=(data.get("cta") or "").strip() or None,
        status="planned",
    )
    db.add(slot)
    db.flush()
    db.refresh(campaign)
    refresh_stage_mix(campaign)
    if campaign.status == "completed":
        campaign.status = "running"
    db.commit()
    db.refresh(slot)
    return slot


def delete_slot(db: Session, slot: CampaignSlot) -> None:
    if slot.status in ("publishing", "published"):
        raise CampaignError("Published posts cannot be deleted")
    campaign = slot.campaign
    db.delete(slot)
    db.flush()
    db.refresh(campaign)
    refresh_stage_mix(campaign)
    db.commit()


async def regenerate_ideas(
    db: Session,
    campaign: SocialCampaign,
    *,
    week_start: Optional[date] = None,
    slot_ids: Optional[list[int]] = None,
) -> list[CampaignSlot]:
    """New topic / hook / CTA for planned posts in one week (or the given posts)."""
    zone = planner.resolve_zone(campaign.timezone)
    targets: list[CampaignSlot] = []
    for slot in campaign.slots:
        if slot.status not in ("planned", "needs_review", "ready"):
            continue
        if slot_ids and slot.id not in slot_ids:
            continue
        if week_start:
            local_day = as_utc(slot.scheduled_at).astimezone(zone).date()
            if not week_start <= local_day < week_start + timedelta(days=7):
                continue
        targets.append(slot)
    if not targets:
        return []
    planned = [
        planner.PlannedSlot(
            index=i + 1,
            scheduled_at=as_utc(s.scheduled_at),
            local_label=as_utc(s.scheduled_at).astimezone(zone).strftime("%a %d %b %H:%M"),
            stage=s.stage,
            format=s.format,
        )
        for i, s in enumerate(targets)
    ]
    avoid = [s.topic for s in campaign.slots if s.topic and s not in targets]
    brief = _brief(campaign)
    await _with_llm(
        db,
        campaign.user_id,
        lambda: planner.fill_slot_ideas(brief, planned, campaign.strategy or {}, avoid_topics=avoid),
    )
    for slot, idea in zip(targets, planned):
        slot.pillar, slot.topic, slot.hook, slot.cta = idea.pillar, idea.topic, idea.hook, idea.cta
        slot.caption = None
        slot.slides = None
        slot.media = None
        slot.hashtags = None
        slot.status = "planned"
    db.commit()
    return targets


# ---------------------------------------------------------------- content


async def _render_slide_png(
    db: Session,
    user: User,
    *,
    headline: str,
    body: str,
    hashtags: list[str],
    template_settings: dict[str, Any],
    background_query: Optional[str],
) -> Optional[str]:
    from app.services.openrouter_service import _ensure_pro1_highlight_markup
    from app.services.weekly_social_media import (
        _pick_background_url,
        _render_local_fallback_png,
        _render_social_card_png,
        _search_background_candidates,
    )

    background_url = None
    if background_query:
        candidates = await _search_background_candidates(db, user, background_query)
        background_url = await _pick_background_url(
            event_title=background_query,
            headline=headline,
            description=body,
            candidates=candidates,
        )
    variant = str(template_settings.get("templateVariant") or "pro-1")
    card_headline = _ensure_pro1_highlight_markup(headline) if variant in ("pro-1", "pro-2") else headline
    png = await _render_social_card_png(
        headline=card_headline,
        description=body,
        story=None,
        hashtags=hashtags,
        background_image_url=background_url,
        template_settings=template_settings,
    )
    return png or _render_local_fallback_png(headline=headline, description=body)


async def prepare_slot(db: Session, slot: CampaignSlot) -> CampaignSlot:
    """Write the caption + slides and render one image per slide."""
    from app.services.social_media_storage import save_png_base64
    from app.services.weekly_social_media import active_template_settings

    campaign = slot.campaign
    user = db.query(User).filter(User.id == slot.user_id).first()
    if not user:
        raise LookupError("User not found")
    slot.status = "generating"
    slot.error_message = None
    db.commit()
    try:
        brief = _brief(campaign)
        if not slot.slides or not slot.caption:
            content = await _with_llm(
                db,
                user.id,
                lambda: planner.generate_post_content(
                    brief,
                    stage=slot.stage,
                    format=slot.format,
                    pillar=slot.pillar or "",
                    topic=slot.topic or campaign.name,
                    hook=slot.hook or "",
                    cta=slot.cta or "",
                ),
            )
            slot.caption = slot.caption or content["caption"]
            slot.hashtags = slot.hashtags or content["hashtags"]
            slot.slides = slot.slides or content["slides"]
        template_settings = active_template_settings(db, user.id)
        media: list[str] = []
        for index, slide in enumerate(slot.slides or []):
            png = await _with_llm(
                db,
                user.id,
                lambda slide=slide, index=index: _render_slide_png(
                    db,
                    user,
                    headline=slide.get("headline") or slot.topic or campaign.name,
                    body=slide.get("body") or "",
                    hashtags=list(slot.hashtags or [])[:3] if index == 0 else [],
                    template_settings=template_settings,
                    background_query=(slot.topic or campaign.name) if index == 0 else None,
                ),
            )
            if not png:
                raise RuntimeError(f"Could not render image for slide {index + 1}")
            media.append(save_png_base64(png))
        if not media:
            raise RuntimeError("No slides to render")
        slot.media = media
        slot.status = "needs_review" if campaign.require_review else "ready"
    except Exception as exc:
        logger.exception("Campaign slot %s content generation failed", slot.id)
        slot.status = "failed"
        slot.error_message = f"Content generation failed: {exc}"[:2000]
    db.commit()
    db.refresh(slot)
    return slot


def approve_slot(db: Session, slot: CampaignSlot) -> CampaignSlot:
    if slot.status != "needs_review":
        raise CampaignError("Only posts waiting for review can be approved")
    slot.status = "ready"
    db.commit()
    db.refresh(slot)
    return slot


# ---------------------------------------------------------------- publish


def build_caption(campaign: SocialCampaign, slot: CampaignSlot, platform: str) -> str:
    parts = [(slot.caption or slot.hook or slot.topic or campaign.name).strip()]
    link = None
    if _lead_page_enabled(campaign):
        link = lead_page_url(campaign, source=platform, slot_id=slot.id)
    elif campaign.cta_url:
        link = campaign.cta_url
    if link and (slot.stage != "awareness" or campaign.goal == "leads"):
        if platform == "facebook":
            parts.append(link)
        else:
            parts.append("Link in bio.")
    tags = [f"#{t}" for t in (slot.hashtags or [])]
    if tags:
        parts.append(" ".join(tags[: (10 if platform == "instagram" else 3)]))
    text = "\n\n".join(p for p in parts if p)
    return text[: 2200 if platform == "instagram" else 63000]


def _media_payload(slot: CampaignSlot) -> tuple[list[str], list[bytes]]:
    from app.services.social_media_storage import public_image_url, resolve_media_path

    urls: list[str] = []
    blobs: list[bytes] = []
    for filename in slot.media or []:
        urls.append(public_image_url(filename))
        blobs.append(resolve_media_path(filename).read_bytes())
    return urls, blobs


async def _publish_carousel_facebook(db: Session, user_id: int, *, message: str, blobs: list[bytes]) -> SocialPostPublishResultItem:
    from app.services.facebook_image_adapt import adapt_social_card_for_facebook_feed
    from app.services.facebook_service import get_valid_facebook_page_context, publish_page_multi_photo

    try:
        page_id, _name, page_token = await get_valid_facebook_page_context(db, user_id, page_id=None)
        result = await publish_page_multi_photo(
            page_token,
            page_id=page_id,
            message=message,
            images=[adapt_social_card_for_facebook_feed(b) for b in blobs],
        )
        post_id = result.get("id")
        return SocialPostPublishResultItem(
            platform="facebook",
            success=True,
            external_id=str(post_id) if post_id else None,
            external_url=f"https://www.facebook.com/{post_id}" if post_id else None,
        )
    except Exception as exc:
        return SocialPostPublishResultItem(platform="facebook", success=False, error=str(exc))


async def _publish_carousel_instagram(db: Session, user_id: int, *, caption: str, urls: list[str]) -> SocialPostPublishResultItem:
    from app.services.instagram_service import get_valid_instagram_context, publish_instagram_carousel_post

    try:
        ig_id, username, token, api_source = await get_valid_instagram_context(db, user_id, instagram_id=None)
        result = await publish_instagram_carousel_post(
            ig_id, token, image_urls=urls, caption=caption, api_source=api_source
        )
        media_id = result.get("id")
        return SocialPostPublishResultItem(
            platform="instagram",
            success=True,
            external_id=str(media_id) if media_id else None,
            external_url=f"https://www.instagram.com/{username}/" if username else None,
        )
    except Exception as exc:
        return SocialPostPublishResultItem(platform="instagram", success=False, error=str(exc))


async def publish_slot(db: Session, slot: CampaignSlot) -> CampaignSlot:
    """Publish a ready post. Claims the row first so two ticks never post twice."""
    from app.services.social_post_copy_service import PublishCopyContext
    from app.services.social_post_platform_publish import publish_to_platform
    from app.services.social_post_publish_service import finalize_history_status, record_publications

    claimed = db.execute(
        update(CampaignSlot)
        .where(CampaignSlot.id == slot.id, CampaignSlot.status.in_(("ready", "failed")))
        .values(status="publishing", updated_at=datetime.now(timezone.utc))
    ).rowcount
    db.commit()
    db.refresh(slot)
    if not claimed:
        raise CampaignError(f"This post is {slot.status} and cannot be published now")
    campaign = slot.campaign

    results: list[SocialPostPublishResultItem] = []
    try:
        if not slot.media:
            raise CampaignError("This post has no images yet. Generate it first.")
        urls, blobs = _media_payload(slot)
        first_headline = (slot.slides or [{}])[0].get("headline") or slot.topic or campaign.name
        history = SocialPostHistory(
            user_id=slot.user_id,
            query=f"Campaign: {campaign.name}"[:512],
            headline=first_headline,
            description=slot.caption,
            story_description=slot.caption,
            hashtags=slot.hashtags or [],
            settings_snapshot={"campaign_id": campaign.id, "campaign_slot_id": slot.id, "format": slot.format},
            media_filename=slot.media[0],
            publish_status="media_ready",
        )
        db.add(history)
        db.commit()
        db.refresh(history)
        slot.social_post_history_id = history.id

        connected = {
            row.platform
            for row in db.query(SocialAccount).filter(SocialAccount.user_id == slot.user_id).all()
        }
        for platform in slot.platforms or campaign.platforms or []:
            if platform not in connected:
                results.append(
                    SocialPostPublishResultItem(
                        platform=platform, success=False, error=f"{platform.title()} is not connected"
                    )
                )
                continue
            caption = build_caption(campaign, slot, platform)
            if slot.format == "carousel" and len(blobs) >= 2:
                if platform == "facebook":
                    results.append(await _publish_carousel_facebook(db, slot.user_id, message=caption, blobs=blobs))
                else:
                    results.append(await _publish_carousel_instagram(db, slot.user_id, caption=caption, urls=urls))
                continue
            ctx = PublishCopyContext(
                headline=first_headline,
                short_description=caption,
                story_caption=caption,
                hashtags=[],
                source_url=None,
            )
            results.append(
                await publish_to_platform(
                    db,
                    slot.user_id,
                    platform,
                    ctx=replace(ctx),
                    image_url=urls[0],
                    image_bytes=blobs[0] if platform == "facebook" else None,
                    platform_options={},
                )
            )
        record_publications(db, slot.user_id, history.id, results)
        finalize_history_status(db, history, results)
        successes = [r for r in results if r.success]
        slot.publish_results = [r.model_dump(mode="json") for r in results]
        if successes:
            slot.status = "published"
            slot.published_at = datetime.now(timezone.utc)
            failures = [r for r in results if not r.success]
            slot.error_message = (
                "; ".join(f"{r.platform}: {r.error}" for r in failures)[:2000] if failures else None
            )
            if campaign.status == "scheduled":
                campaign.status = "running"
        else:
            slot.status = "failed"
            slot.error_message = (
                "; ".join(f"{r.platform}: {r.error}" for r in results)[:2000] or "No platforms to publish to"
            )
    except Exception as exc:
        logger.exception("Campaign slot %s publish failed", slot.id)
        slot.status = "failed"
        slot.error_message = str(exc)[:2000]
    db.commit()
    _maybe_complete(db, campaign)
    db.refresh(slot)
    return slot


def _maybe_complete(db: Session, campaign: SocialCampaign) -> None:
    db.refresh(campaign)
    if campaign.status not in ACTIVE_CAMPAIGN_STATUSES:
        return
    if any(s.status in OPEN_SLOT_STATUSES for s in campaign.slots):
        return
    campaign.status = "completed"
    db.commit()


# ---------------------------------------------------------------- cron


def _reset_stale(db: Session, now: datetime) -> None:
    cutoff = now - STALE_WORK
    db.execute(
        update(CampaignSlot)
        .where(CampaignSlot.status == "generating", CampaignSlot.updated_at < cutoff)
        .values(status="planned")
    )
    db.execute(
        update(CampaignSlot)
        .where(CampaignSlot.status == "publishing", CampaignSlot.updated_at < cutoff)
        .values(
            status="failed",
            error_message="Publishing was interrupted. Check the platforms before retrying.",
        )
    )
    db.commit()


async def run_due(db: Session, *, now: Optional[datetime] = None) -> dict[str, int]:
    """Prepare posts due in the next 48 hours, then publish ready posts whose time has come."""
    now = now or datetime.now(timezone.utc)
    _reset_stale(db, now)

    active = db.query(SocialCampaign.id).filter(SocialCampaign.status.in_(ACTIVE_CAMPAIGN_STATUSES))
    to_prepare = (
        db.query(CampaignSlot)
        .filter(
            CampaignSlot.campaign_id.in_(active),
            CampaignSlot.status == "planned",
            CampaignSlot.scheduled_at <= now + PREPARE_AHEAD,
        )
        .order_by(CampaignSlot.scheduled_at)
        .limit(MAX_PREPARE_PER_TICK)
        .all()
    )
    prepared = 0
    for slot in to_prepare:
        await prepare_slot(db, slot)
        prepared += 1

    to_publish = (
        db.query(CampaignSlot)
        .filter(
            CampaignSlot.campaign_id.in_(active),
            CampaignSlot.status == "ready",
            CampaignSlot.scheduled_at <= now,
        )
        .order_by(CampaignSlot.scheduled_at)
        .limit(MAX_PUBLISH_PER_TICK)
        .all()
    )
    published = 0
    failed = 0
    for slot in to_publish:
        try:
            result = await publish_slot(db, slot)
        except CampaignError:
            continue
        if result.status == "published":
            published += 1
        else:
            failed += 1

    for campaign in db.query(SocialCampaign).filter(SocialCampaign.status.in_(ACTIVE_CAMPAIGN_STATUSES)).all():
        _maybe_complete(db, campaign)
    return {"prepared": prepared, "published": published, "failed": failed}


async def run_due_campaigns() -> dict[str, int]:
    from app.database import SessionLocal

    db = SessionLocal()
    try:
        return await run_due(db)
    finally:
        db.close()


# ---------------------------------------------------------------- leads


def public_lead_page(db: Session, slug: str) -> SocialCampaign:
    campaign = db.query(SocialCampaign).filter(SocialCampaign.lead_page_slug == slug).first()
    if not campaign or not _lead_page_enabled(campaign):
        raise LookupError("Page not found")
    return campaign


def submit_lead(db: Session, campaign: SocialCampaign, data: dict[str, Any]) -> CampaignLead:
    email = (data.get("email") or "").strip()[:320] or None
    phone = (data.get("phone") or "").strip()[:64] or None
    if not email and not phone:
        raise CampaignError("Please enter your email or phone number")
    slot_id = data.get("slot_id")
    if slot_id is not None:
        exists = (
            db.query(CampaignSlot.id)
            .filter(CampaignSlot.id == slot_id, CampaignSlot.campaign_id == campaign.id)
            .first()
        )
        slot_id = slot_id if exists else None
    lead = CampaignLead(
        campaign_id=campaign.id,
        user_id=campaign.user_id,
        name=(data.get("name") or "").strip()[:160] or None,
        email=email,
        phone=phone,
        message=(data.get("message") or "").strip()[:2000] or None,
        source=(data.get("source") or "").strip().lower()[:64] or None,
        slot_id=slot_id,
    )
    db.add(lead)
    db.commit()
    db.refresh(lead)
    return lead
