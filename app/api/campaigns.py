"""Facebook / Instagram campaigns API."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException, status
from sqlalchemy.orm import Session

from app.api.auth import get_current_user
from app.config import settings
from app.database import get_db
from app.models.social_campaign import CampaignLead, CampaignSlot, SocialCampaign
from app.models.user import User
from app.schemas.social_campaign import (
    CampaignAnalyzeRequest,
    CampaignAnalyzeResponse,
    CampaignCreate,
    CampaignCronResponse,
    CampaignDetail,
    CampaignListResponse,
    CampaignSummary,
    CampaignUpdate,
    LeadListResponse,
    LeadResponse,
    MediaLibraryResponse,
    PublicLeadPage,
    PublicLeadSubmit,
    RegenerateRequest,
    SlotCreate,
    SlotMediaRequest,
    SlotResponse,
    SlotUpdate,
)
from app.services import campaign_service as svc

router = APIRouter()

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _bad_request(exc: Exception) -> HTTPException:
    return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


def _not_found(exc: Exception) -> HTTPException:
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))


def _slot_response(slot: CampaignSlot) -> SlotResponse:
    from app.models.reel_video import ReelVideo
    from app.services.social_media_storage import public_image_url
    from sqlalchemy.orm import object_session

    data = SlotResponse.model_validate(slot)
    data.scheduled_at = svc.as_utc(slot.scheduled_at)
    data.published_at = svc.as_utc(slot.published_at)
    data.platforms = list(slot.platforms or [])
    urls: list[str] = []
    reel_id = svc.reel_id_from_media(slot.media)
    from app.services.social_media_storage import media_exists

    for name in slot.media or []:
        if str(name).startswith(svc.REEL_MEDIA_PREFIX):
            continue
        try:
            if not media_exists(str(name)):
                continue
            urls.append(public_image_url(name))
        except Exception:
            continue
    if reel_id:
        session = object_session(slot)
        if session is not None:
            job = session.query(ReelVideo).filter(ReelVideo.id == reel_id).first()
            if job and job.video_url:
                urls.append(job.video_url)
    data.media_urls = urls
    return data


def _summary_fields(db: Session, campaign: SocialCampaign) -> dict:
    slots = campaign.slots
    upcoming = [
        svc.as_utc(s.scheduled_at)
        for s in slots
        if s.status in ("planned", "generating", "needs_review", "ready")
    ]
    lead_count = db.query(CampaignLead).filter(CampaignLead.campaign_id == campaign.id).count()
    return {
        "id": campaign.id,
        "name": campaign.name,
        "goal": campaign.goal,
        "status": campaign.status,
        "platforms": list(campaign.platforms or []),
        "start_date": campaign.start_date,
        "end_date": campaign.end_date,
        "timezone": campaign.timezone,
        "posts_per_week": campaign.posts_per_week,
        "total_posts": sum(1 for s in slots if s.status != "skipped"),
        "published_posts": sum(1 for s in slots if s.status == "published"),
        "needs_review": sum(1 for s in slots if s.status == "needs_review"),
        "failed_posts": sum(1 for s in slots if s.status == "failed"),
        "leads": lead_count,
        "next_post_at": min(upcoming) if upcoming else None,
        "created_at": campaign.created_at,
    }


def _detail(db: Session, campaign: SocialCampaign) -> CampaignDetail:
    return CampaignDetail(
        **_summary_fields(db, campaign),
        brief=campaign.brief,
        offer=campaign.offer,
        audience=campaign.audience,
        brand_voice=campaign.brand_voice,
        cta_url=campaign.cta_url,
        posting_times=list(campaign.posting_times or []),
        require_review=bool(campaign.require_review),
        strategy=campaign.strategy,
        lead_page=campaign.lead_page,
        lead_page_url=svc.lead_page_url(campaign),
        slots=[_slot_response(s) for s in campaign.slots],
    )


def _load_campaign(db: Session, user: User, campaign_id: int) -> SocialCampaign:
    try:
        return svc.get_campaign(db, user.id, campaign_id)
    except LookupError as exc:
        raise _not_found(exc) from exc


def _load_slot(db: Session, user: User, slot_id: int) -> CampaignSlot:
    try:
        return svc.get_slot(db, user.id, slot_id)
    except LookupError as exc:
        raise _not_found(exc) from exc


# ---------------------------------------------------------------- public (no auth)


@router.post("/cron/run-due", response_model=CampaignCronResponse)
async def cron_run_due(authorization: Optional[str] = Header(default=None)):
    """Scheduler tick. Auth: Bearer WEEKLY_CRON_SECRET (same secret as the weekly cron)."""
    secret = (settings.weekly_cron_secret or "").strip()
    if not secret:
        raise HTTPException(status_code=503, detail="WEEKLY_CRON_SECRET is not configured")
    token = authorization[7:].strip() if authorization and authorization.lower().startswith("bearer ") else ""
    if token != secret:
        raise HTTPException(status_code=401, detail="Invalid cron secret")
    try:
        result = await svc.run_due_campaigns()
    except Exception as exc:
        raise HTTPException(
            status_code=500, detail=f"campaign cron failed: {type(exc).__name__}: {exc}"
        ) from exc
    return CampaignCronResponse(**result)


@router.get("/public/lead-page/{slug}", response_model=PublicLeadPage)
def get_public_lead_page(slug: str, db: Session = Depends(get_db)):
    try:
        campaign = svc.public_lead_page(db, slug)
    except LookupError as exc:
        raise _not_found(exc) from exc
    page = {**svc.default_lead_page(campaign), **(campaign.lead_page or {})}
    return PublicLeadPage(
        campaign_name=campaign.name,
        headline=str(page.get("headline") or campaign.name),
        subheadline=page.get("subheadline"),
        button_text=str(page.get("button_text") or "Send"),
        collect_phone=bool(page.get("collect_phone")),
        thank_you=str(page.get("thank_you") or "Thanks! We will be in touch soon."),
    )


@router.post("/public/lead-page/{slug}", status_code=201)
def submit_public_lead(slug: str, payload: PublicLeadSubmit, db: Session = Depends(get_db)):
    try:
        campaign = svc.public_lead_page(db, slug)
    except LookupError as exc:
        raise _not_found(exc) from exc
    if payload.website:
        # Bot filled the honeypot: answer like a success, store nothing.
        return {"ok": True}
    if payload.email and not EMAIL_RE.match(payload.email.strip()):
        raise HTTPException(status_code=400, detail="Please enter a valid email address")
    try:
        svc.submit_lead(db, campaign, payload.model_dump())
    except svc.CampaignError as exc:
        raise _bad_request(exc) from exc
    return {"ok": True}


# ---------------------------------------------------------------- campaigns


@router.get("", response_model=CampaignListResponse)
def list_campaigns(db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    rows = svc.list_campaigns(db, current_user.id)
    return CampaignListResponse(campaigns=[CampaignSummary(**_summary_fields(db, c)) for c in rows])


@router.post("", response_model=CampaignDetail, status_code=201)
async def create_campaign(
    payload: CampaignCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    try:
        campaign = await svc.create_campaign(db, current_user, payload.model_dump())
    except svc.CampaignError as exc:
        raise _bad_request(exc) from exc
    return _detail(db, campaign)


@router.post("/analyze-brand", response_model=CampaignAnalyzeResponse)
async def analyze_brand(
    payload: CampaignAnalyzeRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Fetch website + Facebook Page signals and draft campaign brief fields."""
    try:
        result = await svc.analyze_brand_sources(
            db,
            current_user,
            website_url=payload.website_url,
            facebook_page_id=payload.facebook_page_id,
        )
    except svc.CampaignError as exc:
        raise _bad_request(exc) from exc
    return CampaignAnalyzeResponse(**result)


@router.get("/media-library", response_model=MediaLibraryResponse)
def media_library(
    limit: int = 40,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Recent graphics from social history and campaign posts for this account."""
    capped = max(1, min(int(limit or 40), 100))
    return MediaLibraryResponse(items=svc.list_media_library(db, current_user.id, limit=capped))


@router.get("/{campaign_id}", response_model=CampaignDetail)
def get_campaign(campaign_id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    return _detail(db, _load_campaign(db, current_user, campaign_id))


@router.patch("/{campaign_id}", response_model=CampaignDetail)
def update_campaign(
    campaign_id: int,
    payload: CampaignUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    campaign = _load_campaign(db, current_user, campaign_id)
    try:
        svc.update_campaign(db, campaign, payload.model_dump(exclude_unset=True))
    except svc.CampaignError as exc:
        raise _bad_request(exc) from exc
    return _detail(db, campaign)


@router.delete("/{campaign_id}", status_code=204)
def delete_campaign(campaign_id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    campaign = _load_campaign(db, current_user, campaign_id)
    db.delete(campaign)
    db.commit()


@router.post("/{campaign_id}/regenerate", response_model=CampaignDetail)
async def regenerate_ideas(
    campaign_id: int,
    payload: RegenerateRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    campaign = _load_campaign(db, current_user, campaign_id)
    changed = await svc.regenerate_ideas(
        db, campaign, week_start=payload.week_start, slot_ids=payload.slot_ids
    )
    if not changed:
        raise HTTPException(status_code=400, detail="No unpublished posts to regenerate")
    db.refresh(campaign)
    return _detail(db, campaign)


@router.post("/{campaign_id}/slots", response_model=SlotResponse, status_code=201)
def add_slot(
    campaign_id: int,
    payload: SlotCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    campaign = _load_campaign(db, current_user, campaign_id)
    try:
        slot = svc.add_slot(db, campaign, payload.model_dump())
    except svc.CampaignError as exc:
        raise _bad_request(exc) from exc
    return _slot_response(slot)


@router.get("/{campaign_id}/leads", response_model=LeadListResponse)
def list_leads(campaign_id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    campaign = _load_campaign(db, current_user, campaign_id)
    return LeadListResponse(leads=[LeadResponse.model_validate(l) for l in campaign.leads])


# ---------------------------------------------------------------- slots


@router.patch("/slots/{slot_id}", response_model=SlotResponse)
def update_slot(
    slot_id: int,
    payload: SlotUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    slot = _load_slot(db, current_user, slot_id)
    data = payload.model_dump(exclude_unset=True)
    if "slides" in data and data["slides"] is not None:
        data["slides"] = [dict(s) for s in data["slides"]]
    try:
        svc.update_slot(db, slot, data)
    except svc.CampaignError as exc:
        raise _bad_request(exc) from exc
    return _slot_response(slot)


@router.delete("/slots/{slot_id}", status_code=204)
def delete_slot(slot_id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    slot = _load_slot(db, current_user, slot_id)
    try:
        svc.delete_slot(db, slot)
    except svc.CampaignError as exc:
        raise _bad_request(exc) from exc


@router.post("/slots/{slot_id}/generate", response_model=SlotResponse)
async def generate_slot(slot_id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    slot = _load_slot(db, current_user, slot_id)
    if slot.status not in ("planned", "needs_review", "ready", "failed"):
        raise HTTPException(status_code=400, detail=f"A {slot.status} post cannot be regenerated")
    slot.caption = None
    slot.slides = None
    slot.media = None
    db.commit()
    await svc.prepare_slot(db, slot)
    return _slot_response(slot)


@router.post("/slots/{slot_id}/regenerate-graphic", response_model=SlotResponse)
async def regenerate_slot_graphic(
    slot_id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)
):
    """Re-render images from current slide text without rewriting caption/copy."""
    slot = _load_slot(db, current_user, slot_id)
    try:
        await svc.regenerate_slot_graphic(db, slot)
    except svc.CampaignError as exc:
        raise _bad_request(exc) from exc
    return _slot_response(slot)


@router.post("/slots/{slot_id}/media", response_model=SlotResponse)
async def set_slot_media(
    slot_id: int,
    payload: SlotMediaRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Replace slot graphics with uploaded/library images, branded with logo + caption."""
    slot = _load_slot(db, current_user, slot_id)
    try:
        await svc.set_slot_media(
            db,
            slot,
            images_base64=payload.images_base64,
            filenames=payload.filenames,
        )
    except svc.CampaignError as exc:
        raise _bad_request(exc) from exc
    return _slot_response(slot)


@router.post("/slots/{slot_id}/approve", response_model=SlotResponse)
def approve_slot(slot_id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    slot = _load_slot(db, current_user, slot_id)
    try:
        svc.approve_slot(db, slot)
    except svc.CampaignError as exc:
        raise _bad_request(exc) from exc
    return _slot_response(slot)


@router.post("/slots/{slot_id}/publish-now", response_model=SlotResponse)
async def publish_slot_now(slot_id: int, db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    slot = _load_slot(db, current_user, slot_id)
    if slot.status == "needs_review":
        svc.approve_slot(db, slot)
    if slot.status == "planned":
        await svc.prepare_slot(db, slot)
        if slot.status == "needs_review":
            svc.approve_slot(db, slot)
    try:
        await svc.publish_slot(db, slot)
    except svc.CampaignError as exc:
        raise _bad_request(exc) from exc
    return _slot_response(slot)
