"""Reel Studio generation + multi-platform publish API."""

from __future__ import annotations

import logging
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.database import get_db
from app.models.reel_video import ReelVideo
from app.models.user import User
from app.schemas.reels import (
    ReelFormsResponse,
    ReelGenerateRequest,
    ReelListResponse,
    ReelPublishRequest,
    ReelPublishResult,
    ReelVideoResponse,
)
from app.api.auth import get_current_user
from app.services.campaign_service import CampaignError, analyze_brand_sources
from app.services.reel_publish_service import publish_reel_video
from app.services.reel_studio_service import (
    ReelStudioError,
    callback_url_for_api,
    create_video,
    extract_forms_design,
    get_video,
    list_forms,
    merge_brand_into_design,
    merge_manual_and_auto_tags,
    normalize_tags,
    normalize_website_url,
    resolve_reel_credentials,
    suggest_reel_tags,
    tags_from_design,
)

logger = logging.getLogger(__name__)
router = APIRouter()


def _job_to_response(job: ReelVideo) -> ReelVideoResponse:
    publish_results = None
    raw = job.publish_results
    if isinstance(raw, list):
        publish_results = [
            ReelPublishResult(
                platform=str(item.get("platform") or ""),
                ok=bool(item.get("ok")),
                external_id=item.get("external_id"),
                url=item.get("url"),
                error=item.get("error"),
            )
            for item in raw
            if isinstance(item, dict)
        ]
    design = job.design if isinstance(job.design, dict) else None
    return ReelVideoResponse(
        id=job.id,
        status=job.status,
        title=job.title,
        website_url=job.website_url,
        agency_id=job.agency_id,
        error=job.error,
        video_url=job.video_url,
        tags=tags_from_design(design) or None,
        design=design,
        publish_results=publish_results,
        created_at=job.created_at,
        updated_at=job.updated_at,
    )


def _normalize_remote_status(payload: dict[str, Any]) -> tuple[str, Optional[str], Optional[str]]:
    status_raw = str(
        payload.get("status")
        or payload.get("state")
        or payload.get("phase")
        or ""
    ).strip().lower()
    output = payload.get("output") if isinstance(payload.get("output"), dict) else {}
    video_url = (
        payload.get("videoUrl")
        or payload.get("video_url")
        or payload.get("url")
        or output.get("videoUrl")
        or output.get("video_url")
    )
    error = payload.get("error") or payload.get("message")
    normalized_url = str(video_url) if video_url else None
    if status_raw in {"done", "finished", "completed", "complete", "success", "succeeded"}:
        return "done", normalized_url, None
    if status_raw in {"failed", "error", "errored"}:
        return "failed", None, str(error or "Reel generation failed")[:2000]
    if status_raw in {"expired"}:
        return "expired", None, str(error or "Reel expired")[:2000]
    if status_raw in {"processing", "running", "rendering", "in_progress"}:
        return "processing", normalized_url, None
    return "queued", normalized_url, None


async def _refresh_job_from_remote(db: Session, user: User, job: ReelVideo) -> ReelVideo:
    if job.status in {"done", "failed", "expired"} and job.video_url:
        return job
    try:
        credentials = resolve_reel_credentials(db, user)
        remote = await get_video(credentials, job.id)
    except ReelStudioError as exc:
        logger.info("Reel status poll skipped for %s: %s", job.id, exc)
        return job
    except Exception as exc:
        logger.warning("Reel status poll failed for %s: %s", job.id, exc)
        return job

    status_value, video_url, error = _normalize_remote_status(remote)
    changed = False
    if status_value and status_value != job.status:
        job.status = status_value
        changed = True
    if video_url and video_url != job.video_url:
        job.video_url = video_url
        changed = True
    if error and error != job.error:
        job.error = error
        changed = True
    if changed:
        db.add(job)
        db.commit()
        db.refresh(job)
    return job


@router.get("/forms", response_model=ReelFormsResponse)
async def get_reel_forms(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    try:
        credentials = resolve_reel_credentials(db, current_user)
        payload = await list_forms(credentials)
    except ReelStudioError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    design = extract_forms_design(payload)
    return ReelFormsResponse(agency_id=credentials.agency_id, design=design, raw=payload)


@router.post("/generate", response_model=ReelVideoResponse, status_code=status.HTTP_202_ACCEPTED)
async def generate_reel(
    body: ReelGenerateRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    website_url = normalize_website_url(body.website_url)
    if not website_url:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="websiteUrl is required")

    try:
        credentials = resolve_reel_credentials(db, current_user)
        forms_payload = await list_forms(credentials)
        design = extract_forms_design(forms_payload)
    except ReelStudioError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    brand_draft: dict[str, Any] = {}
    try:
        analyzed = await analyze_brand_sources(db, current_user, website_url=website_url)
        brand_draft = analyzed.get("draft") or {}
    except CampaignError as exc:
        logger.info("Reel brand analysis soft-failed: %s", exc)
    except Exception as exc:
        logger.warning("Reel brand analysis failed: %s", exc)

    title = body.title.strip()
    brief = (body.brief or "").strip()
    brand_name = ""
    if isinstance(brand_draft.get("name_suggestion"), str):
        brand_name = brand_draft["name_suggestion"].strip()
    if not brand_name and isinstance(design.get("brand"), str):
        brand_name = design["brand"].strip()
    elif not brand_name and isinstance(design.get("brand"), dict):
        brand_name = str(design["brand"].get("name") or "").strip()

    manual_tags = normalize_tags(body.tags)
    from app.services.campaign_service import _with_llm

    auto_tags = await _with_llm(
        db,
        current_user.id,
        lambda: suggest_reel_tags(title, brief, brand_name),
    )
    merged_tags = merge_manual_and_auto_tags(manual_tags, auto_tags)

    design = merge_brand_into_design(
        design,
        website_url=website_url,
        title=title,
        brief=brief,
        brand_draft=brand_draft,
        tags=merged_tags,
        duration_seconds=body.duration_seconds,
    )

    try:
        callback_url = callback_url_for_api()
        created = await create_video(
            credentials,
            design=design,
            callback_url=callback_url,
            website_url=website_url,
        )
    except ReelStudioError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc

    video_id = str(created.get("id") or created.get("videoId") or "").strip()
    if not video_id:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Reel Studio did not return a video id",
        )

    remote_status, video_url, error = _normalize_remote_status(created)
    job = ReelVideo(
        id=video_id,
        user_id=current_user.id,
        agency_id=credentials.agency_id,
        website_url=website_url,
        title=title,
        status=remote_status or "queued",
        error=error,
        video_url=video_url,
        design=design,
    )
    db.add(job)
    db.commit()
    db.refresh(job)
    return _job_to_response(job)


@router.get("", response_model=ReelListResponse)
async def list_reels(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    rows = (
        db.query(ReelVideo)
        .filter(ReelVideo.user_id == current_user.id)
        .order_by(ReelVideo.created_at.desc())
        .limit(50)
        .all()
    )
    return ReelListResponse(items=[_job_to_response(row) for row in rows], total=len(rows))


@router.get("/{reel_id}", response_model=ReelVideoResponse)
async def get_reel(
    reel_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    job = (
        db.query(ReelVideo)
        .filter(ReelVideo.id == reel_id, ReelVideo.user_id == current_user.id)
        .first()
    )
    if not job:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Reel not found")
    job = await _refresh_job_from_remote(db, current_user, job)
    return _job_to_response(job)


@router.post("/{reel_id}/publish", response_model=ReelVideoResponse)
async def publish_reel(
    reel_id: str,
    body: ReelPublishRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    job = (
        db.query(ReelVideo)
        .filter(ReelVideo.id == reel_id, ReelVideo.user_id == current_user.id)
        .first()
    )
    if not job:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Reel not found")
    job = await _refresh_job_from_remote(db, current_user, job)
    try:
        await publish_reel_video(
            db,
            current_user,
            job,
            platforms=list(body.platforms),
            caption=body.caption,
            tags=normalize_tags(body.tags) or tags_from_design(
                job.design if isinstance(job.design, dict) else None
            ),
            privacy=body.privacy or "public",
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    db.refresh(job)
    return _job_to_response(job)

