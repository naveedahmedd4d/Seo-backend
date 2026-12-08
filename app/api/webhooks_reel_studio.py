"""Signed webhook for Reel Studio video.finished callbacks."""

from __future__ import annotations

import json
import logging
from typing import Any, Optional

from fastapi import APIRouter, Depends, Header, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app.config import settings
from app.database import get_db
from app.models.reel_video import ReelVideo
from app.services.reel_studio_service import (
    find_api_key_for_user,
    verify_callback_signature,
)

logger = logging.getLogger(__name__)
router = APIRouter()


def _extract_event(payload: dict[str, Any]) -> tuple[str, Optional[str], Optional[str], Optional[str]]:
    event = str(
        payload.get("type")
        or payload.get("event")
        or payload.get("name")
        or ""
    ).strip().lower()
    data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
    video_id = str(
        data.get("id")
        or data.get("videoId")
        or payload.get("id")
        or payload.get("videoId")
        or ""
    ).strip() or None
    status_raw = str(
        data.get("status")
        or payload.get("status")
        or ""
    ).strip().lower()
    video_url = (
        data.get("videoUrl")
        or data.get("video_url")
        or data.get("url")
        or payload.get("videoUrl")
        or payload.get("video_url")
    )
    error = data.get("error") or payload.get("error") or payload.get("message")
    if event in {"video.finished", "video.completed", "finished", "completed"} or status_raw in {
        "done",
        "finished",
        "completed",
        "success",
    }:
        return "finished", video_id, (str(video_url) if video_url else None), None
    if event in {"video.failed", "failed"} or status_raw in {"failed", "error"}:
        return "failed", video_id, None, str(error or "Reel generation failed")[:2000]
    if event in {"video.expired", "expired"} or status_raw == "expired":
        return "expired", video_id, None, str(error or "Reel expired")[:2000]
    return event or "unknown", video_id, (str(video_url) if video_url else None), (
        str(error)[:2000] if error else None
    )


@router.post("/reel-studio")
async def reel_studio_webhook(
    request: Request,
    db: Session = Depends(get_db),
    x_reelstudio_signature: Optional[str] = Header(default=None, alias="X-ReelStudio-Signature"),
):
    raw = await request.body()
    try:
        payload = json.loads(raw.decode("utf-8") or "{}")
    except Exception:
        return JSONResponse({"ok": False, "error": "invalid json"}, status_code=400)

    if not isinstance(payload, dict):
        return JSONResponse({"ok": False, "error": "invalid payload"}, status_code=400)

    event, video_id, video_url, error = _extract_event(payload)
    if not video_id:
        return JSONResponse({"ok": False, "error": "missing video id"}, status_code=400)

    job = db.query(ReelVideo).filter(ReelVideo.id == video_id).first()
    if not job:
        logger.info("Reel webhook for unknown video id=%s event=%s", video_id, event)
        return {"ok": True, "ignored": True}

    api_key = find_api_key_for_user(db, job.user_id) or (
        (getattr(settings, "reel_api_key", None) or "").strip() or None
    )
    if not api_key or not verify_callback_signature(raw, x_reelstudio_signature, api_key):
        logger.warning("Reel webhook signature rejected for video id=%s", video_id)
        return JSONResponse({"ok": False, "error": "invalid signature"}, status_code=401)

    if event == "finished":
        job.status = "done"
        if video_url:
            job.video_url = video_url
        job.error = None
    elif event == "failed":
        job.status = "failed"
        job.error = error or "Reel generation failed"
    elif event == "expired":
        job.status = "expired"
        job.error = error or "Reel expired"
    else:
        if video_url:
            job.video_url = video_url
            job.status = "done"
        elif error:
            job.status = "failed"
            job.error = error

    db.add(job)
    db.commit()
    return {"ok": True, "id": video_id, "status": job.status}
