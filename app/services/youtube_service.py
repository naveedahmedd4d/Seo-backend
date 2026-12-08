"""YouTube OAuth + Shorts upload (Google YouTube Data API v3)."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Optional
from urllib.parse import urlencode

import httpx
from sqlalchemy.orm import Session

from app.models.social_account import SocialAccount
from app.services.http_ssl import httpx_verify, with_ssl_retry
from app.services.oauth_pkce import generate_pkce_pair
from app.services.social_account_service import (
    get_account_metadata,
    get_decrypted_access_token,
    get_decrypted_refresh_token,
    get_user_social_account,
    upsert_social_account_tokens,
)
from app.services.social_platform_app_service import OAuthAppCredentials, get_youtube_app_credentials

logger = logging.getLogger(__name__)

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
YOUTUBE_API_BASE = "https://www.googleapis.com/youtube/v3"
YOUTUBE_UPLOAD_URL = "https://www.googleapis.com/upload/youtube/v3/videos"

YOUTUBE_SCOPES = " ".join(
    [
        "openid",
        "email",
        "https://www.googleapis.com/auth/youtube.upload",
        "https://www.googleapis.com/auth/youtube.force-ssl",
    ]
)


def build_authorization_url(
    credentials: OAuthAppCredentials,
    state: str,
    *,
    code_challenge: str,
) -> str:
    params = {
        "client_id": credentials.client_id,
        "redirect_uri": credentials.redirect_uri,
        "response_type": "code",
        "scope": YOUTUBE_SCOPES,
        "state": state,
        "access_type": "offline",
        "prompt": "consent",
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
    }
    return f"{GOOGLE_AUTH_URL}?{urlencode(params)}"


async def _exchange_token(
    credentials: OAuthAppCredentials,
    data: dict[str, str],
) -> dict[str, Any]:
    payload = {
        **data,
        "client_id": credentials.client_id,
        "client_secret": credentials.client_secret,
    }

    async def _post() -> httpx.Response:
        async with httpx.AsyncClient(timeout=30.0, verify=httpx_verify()) as client:
            return await client.post(
                GOOGLE_TOKEN_URL,
                data=payload,
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )

    response = await with_ssl_retry(_post)
    if response.status_code >= 400:
        logger.error("YouTube token exchange failed: %s", response.text)
        response.raise_for_status()
    return response.json()


async def exchange_code_for_tokens(
    credentials: OAuthAppCredentials,
    code: str,
    code_verifier: str,
) -> dict[str, Any]:
    return await _exchange_token(
        credentials,
        {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": credentials.redirect_uri,
            "code_verifier": code_verifier,
        },
    )


async def refresh_access_token(
    credentials: OAuthAppCredentials,
    refresh_token: str,
) -> dict[str, Any]:
    return await _exchange_token(
        credentials,
        {
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
        },
    )


def _expires_at_from_token_payload(payload: dict[str, Any]) -> Optional[datetime]:
    expires_in = payload.get("expires_in")
    if not expires_in:
        return None
    return datetime.now(timezone.utc) + timedelta(seconds=int(expires_in))


async def fetch_channel_label(access_token: str) -> str:
    async def _get() -> httpx.Response:
        async with httpx.AsyncClient(timeout=30.0, verify=httpx_verify()) as client:
            return await client.get(
                f"{YOUTUBE_API_BASE}/channels",
                params={"part": "snippet", "mine": "true"},
                headers={"Authorization": f"Bearer {access_token}"},
            )

    response = await with_ssl_retry(_get)
    if response.status_code >= 400:
        logger.warning("YouTube channels lookup failed: %s", response.text[:300])
        return "YouTube"
    items = response.json().get("items") or []
    if not items:
        return "YouTube"
    title = (items[0].get("snippet") or {}).get("title")
    return str(title or "YouTube")


async def save_youtube_account_from_code(
    db: Session,
    user_id: int,
    code: str,
    code_verifier: str,
    *,
    redirect_uri: Optional[str] = None,
) -> SocialAccount:
    credentials = get_youtube_app_credentials(db, user_id, redirect_uri=redirect_uri)
    if not credentials:
        raise ValueError("YouTube app credentials not found. Connect again from Social accounts.")

    token_payload = await exchange_code_for_tokens(credentials, code, code_verifier)
    access_token = token_payload["access_token"]
    refresh_token = token_payload.get("refresh_token")
    expires_at = _expires_at_from_token_payload(token_payload)
    label = await fetch_channel_label(access_token)

    return upsert_social_account_tokens(
        db,
        user_id,
        "youtube",
        access_token=access_token,
        refresh_token=refresh_token,
        token_expires_at=expires_at,
        account_label=label,
        metadata={"channel_title": label},
    )


async def get_valid_youtube_access_token(db: Session, user_id: int) -> str:
    account = get_user_social_account(db, user_id, "youtube")
    if not account:
        raise ValueError("YouTube account not connected")

    credentials = get_youtube_app_credentials(db, user_id)
    if not credentials:
        raise ValueError("YouTube app credentials missing")

    if account.token_expires_at:
        expires_at = account.token_expires_at
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
        if expires_at <= datetime.now(timezone.utc) + timedelta(minutes=2):
            refresh_token = get_decrypted_refresh_token(account)
            if refresh_token:
                token_payload = await refresh_access_token(credentials, refresh_token)
                upsert_social_account_tokens(
                    db,
                    user_id,
                    "youtube",
                    access_token=token_payload["access_token"],
                    refresh_token=token_payload.get("refresh_token") or refresh_token,
                    token_expires_at=_expires_at_from_token_payload(token_payload),
                    account_label=account.account_label,
                    metadata=get_account_metadata(account),
                )
                return token_payload["access_token"]

    return get_decrypted_access_token(account)


def start_youtube_oauth_pkce() -> tuple[str, str]:
    return generate_pkce_pair()


def _shorts_title(title: str) -> str:
    cleaned = " ".join((title or "Shorts").split()).strip() or "Shorts"
    if "#shorts" not in cleaned.lower():
        cleaned = f"{cleaned} #Shorts"
    return cleaned[:100]


async def _download_video_bytes(video_url: str) -> tuple[bytes, str]:
    async def _get() -> httpx.Response:
        async with httpx.AsyncClient(timeout=120.0, verify=httpx_verify(), follow_redirects=True) as client:
            return await client.get(video_url)

    response = await with_ssl_retry(_get)
    if response.status_code >= 400:
        raise ValueError(f"Could not download reel video ({response.status_code})")
    content_type = response.headers.get("content-type") or "video/mp4"
    return response.content, content_type.split(";")[0].strip()


async def publish_youtube_short(
    db: Session,
    user_id: int,
    *,
    video_url: str,
    title: str,
    description: str,
    tags: Optional[list[str]] = None,
    privacy_status: str = "public",
) -> dict[str, Any]:
    from app.services.reel_studio_service import normalize_tags

    access_token = await get_valid_youtube_access_token(db, user_id)
    video_bytes, content_type = await _download_video_bytes(video_url)
    if not video_bytes:
        raise ValueError("Downloaded reel video was empty")

    privacy = privacy_status if privacy_status in {"public", "unlisted", "private"} else "public"
    snippet_title = _shorts_title(title)
    desc = (description or "").strip()
    if "#shorts" not in desc.lower():
        desc = f"{desc}\n\n#Shorts".strip()

    snippet: dict[str, Any] = {
        "title": snippet_title,
        "description": desc[:5000],
        "categoryId": "22",
    }
    yt_tags = normalize_tags(tags, limit=15)
    if "Shorts" not in yt_tags and "shorts" not in {t.lower() for t in yt_tags}:
        yt_tags = (yt_tags + ["Shorts"])[:15]
    if yt_tags:
        snippet["tags"] = yt_tags

    metadata = {
        "snippet": snippet,
        "status": {
            "privacyStatus": privacy,
            "selfDeclaredMadeForKids": False,
        },
    }

    async def _init() -> httpx.Response:
        async with httpx.AsyncClient(timeout=60.0, verify=httpx_verify()) as client:
            return await client.post(
                YOUTUBE_UPLOAD_URL,
                params={
                    "uploadType": "resumable",
                    "part": "snippet,status",
                },
                headers={
                    "Authorization": f"Bearer {access_token}",
                    "Content-Type": "application/json; charset=UTF-8",
                    "X-Upload-Content-Length": str(len(video_bytes)),
                    "X-Upload-Content-Type": content_type or "video/mp4",
                },
                json=metadata,
            )

    init_response = await with_ssl_retry(_init)
    if init_response.status_code >= 400:
        logger.error("YouTube resumable init failed: %s", init_response.text[:500])
        init_response.raise_for_status()

    upload_url = init_response.headers.get("location")
    if not upload_url:
        raise ValueError("YouTube did not return an upload URL")

    async def _upload() -> httpx.Response:
        async with httpx.AsyncClient(timeout=300.0, verify=httpx_verify()) as client:
            return await client.put(
                upload_url,
                content=video_bytes,
                headers={
                    "Authorization": f"Bearer {access_token}",
                    "Content-Type": content_type or "video/mp4",
                    "Content-Length": str(len(video_bytes)),
                },
            )

    upload_response = await with_ssl_retry(_upload)
    if upload_response.status_code >= 400:
        logger.error("YouTube upload failed: %s", upload_response.text[:500])
        upload_response.raise_for_status()
    return upload_response.json()
