import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Optional
from urllib.parse import urlencode

import httpx
from sqlalchemy.orm import Session

from app.models.social_account import SocialAccount
from app.services.http_ssl import httpx_verify
from app.services.meta_graph_service import (
    META_AUTH_URL,
    exchange_code_for_user_token,
    graph_get,
    graph_post,
)
from app.services.social_account_service import (
    get_account_metadata,
    get_decrypted_access_token,
    get_user_social_account,
    update_social_account_metadata,
    upsert_social_account_tokens,
)
from app.services.social_platform_app_service import (
    InstagramOAuthCredentials,
    OAuthAppCredentials,
    get_instagram_app_credentials,
)

logger = logging.getLogger(__name__)

INSTAGRAM_GRAPH_VERSION = "v26.0"
INSTAGRAM_GRAPH_BASE = f"https://graph.instagram.com/{INSTAGRAM_GRAPH_VERSION}"
# Legacy Instagram Login (unavailable for newer Meta apps).
INSTAGRAM_AUTH_URL = "https://www.instagram.com/oauth/authorize"
INSTAGRAM_TOKEN_URL = "https://api.instagram.com/oauth/access_token"
INSTAGRAM_LONG_LIVED_TOKEN_URL = "https://graph.instagram.com/access_token"
INSTAGRAM_REFRESH_TOKEN_URL = "https://graph.instagram.com/refresh_access_token"
INSTAGRAM_SCOPES = "instagram_business_basic,instagram_business_content_publish"


class InstagramGraphError(Exception):
    """An Instagram OAuth or Graph API request failed."""


def _raise_instagram_error(response: httpx.Response, action: str) -> None:
    detail: Optional[str] = None
    try:
        payload = response.json()
        if isinstance(payload, dict):
            error = payload.get("error")
            if isinstance(error, dict):
                detail = error.get("error_user_msg") or error.get("message")
            detail = detail or payload.get("error_message")
    except Exception:  # noqa: BLE001 - an upstream error may not be JSON
        detail = None
    raise InstagramGraphError(
        f"{action} failed ({response.status_code}): {detail or 'Instagram API error'}"
    )


def build_authorization_url(credentials: InstagramOAuthCredentials, state: str) -> str:
    """Build Facebook Login for Business URL (Instagram API with Unified Login).

    Newer Meta apps cannot use instagram.com/oauth/authorize. Unified Login uses
    the Meta App ID + a Facebook Login for Business config_id.
    """
    params = {
        "client_id": credentials.client_id,
        "config_id": credentials.config_id,
        "redirect_uri": credentials.redirect_uri,
        "response_type": "code",
        "state": state,
        "display": "popup",
        # Always show Instagram + Facebook login options.
        "prompt": "login",
    }
    return f"{META_AUTH_URL}?{urlencode(params)}"


async def exchange_code_for_instagram_token(
    credentials: OAuthAppCredentials,
    code: str,
) -> dict[str, Any]:
    async with httpx.AsyncClient(timeout=30.0, verify=httpx_verify()) as client:
        response = await client.post(
            INSTAGRAM_TOKEN_URL,
            data={
                "client_id": credentials.client_id,
                "client_secret": credentials.client_secret,
                "grant_type": "authorization_code",
                "redirect_uri": credentials.redirect_uri,
                "code": code,
            },
        )
    if response.status_code >= 400:
        logger.error("Instagram code exchange failed: %s", response.text)
        _raise_instagram_error(response, "Instagram authorization")
    return response.json()


async def exchange_long_lived_instagram_token(
    credentials: OAuthAppCredentials,
    short_lived_token: str,
) -> dict[str, Any]:
    async with httpx.AsyncClient(timeout=30.0, verify=httpx_verify()) as client:
        # The long-lived token endpoint is separate from the authorization-code
        # endpoint: it accepts GET query parameters, not a POST form body.
        response = await client.get(
            INSTAGRAM_LONG_LIVED_TOKEN_URL,
            params={
                "grant_type": "ig_exchange_token",
                "client_secret": credentials.client_secret,
                "access_token": short_lived_token,
            },
        )
    if response.status_code >= 400:
        logger.error("Instagram long-lived token exchange failed: %s", response.text)
        _raise_instagram_error(response, "Instagram long-lived token exchange")
    return response.json()


async def refresh_long_lived_instagram_token(access_token: str) -> dict[str, Any]:
    async with httpx.AsyncClient(timeout=30.0, verify=httpx_verify()) as client:
        response = await client.get(
            INSTAGRAM_REFRESH_TOKEN_URL,
            params={
                "grant_type": "ig_refresh_token",
                "access_token": access_token,
            },
        )
    if response.status_code >= 400:
        logger.error("Instagram token refresh failed: %s", response.text)
        _raise_instagram_error(response, "Instagram token refresh")
    return response.json()


async def instagram_graph_get(
    path: str,
    access_token: str,
    *,
    params: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    url = path if path.startswith("http") else f"{INSTAGRAM_GRAPH_BASE}/{path.lstrip('/')}"
    async with httpx.AsyncClient(timeout=30.0, verify=httpx_verify()) as client:
        response = await client.get(
            url,
            params=dict(params or {}),
            headers={"Authorization": f"Bearer {access_token}"},
        )
    if response.status_code >= 400:
        logger.error("Instagram Graph GET %s failed: %s", path, response.text)
        _raise_instagram_error(response, f"Instagram Graph GET {path}")
    return response.json()


async def instagram_graph_post(
    path: str,
    access_token: str,
    *,
    data: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    url = path if path.startswith("http") else f"{INSTAGRAM_GRAPH_BASE}/{path.lstrip('/')}"
    async with httpx.AsyncClient(timeout=60.0, verify=httpx_verify()) as client:
        response = await client.post(
            url,
            data=dict(data or {}),
            headers={"Authorization": f"Bearer {access_token}"},
        )
    if response.status_code >= 400:
        logger.error("Instagram Graph POST %s failed: %s", path, response.text)
        _raise_instagram_error(response, f"Instagram Graph POST {path}")
    return response.json()


def _expires_at_from_seconds(seconds: Optional[int]) -> Optional[datetime]:
    if not seconds:
        return None
    return datetime.now(timezone.utc) + timedelta(seconds=int(seconds))


async def save_instagram_account_from_code(
    db: Session,
    user_id: int,
    code: str,
    *,
    redirect_uri: Optional[str] = None,
    config_id: Optional[str] = None,
) -> SocialAccount:
    credentials = get_instagram_app_credentials(
        db, user_id, redirect_uri=redirect_uri, config_id=config_id
    )
    if not credentials:
        raise ValueError(
            "Instagram Unified Login is not configured. Enter Meta App ID, App Secret, "
            "and the Facebook Login for Business config_id from Instagram → API setup "
            "with Unified login."
        )

    # Unified Login returns a Business Integration System User access token via
    # graph.facebook.com (Meta App ID/secret — not Instagram App ID).
    token_payload = await exchange_code_for_user_token(credentials, code)
    access_token = str(token_payload.get("access_token") or "")
    if not access_token:
        raise ValueError("Instagram Unified Login did not return an access token.")

    accounts_payload = await graph_get(
        "me/assigned_instagram_accounts",
        access_token,
        params={"fields": "id,username"},
    )
    rows = accounts_payload.get("data") if isinstance(accounts_payload, dict) else None
    if not isinstance(rows, list) or not rows:
        raise ValueError(
            "No Instagram professional accounts were shared. On the Meta dialog, select "
            "your Instagram Business/Creator account and grant instagram_basic + "
            "instagram_content_publish."
        )

    instagram_accounts: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict) or not row.get("id"):
            continue
        instagram_accounts.append(
            {
                "id": str(row["id"]),
                "username": str(row.get("username") or row["id"]),
            }
        )
    if not instagram_accounts:
        raise ValueError("Instagram returned no usable professional account IDs.")

    default = instagram_accounts[0]
    client_business = await graph_get("me", access_token, params={"fields": "client_business_id"})
    metadata: dict[str, Any] = {
        "instagram_accounts": instagram_accounts,
        "default_instagram_id": default["id"],
        "default_username": default["username"],
        "auth_method": "unified_login",
        "config_id": credentials.config_id,
        "client_business_id": client_business.get("client_business_id"),
    }

    return upsert_social_account_tokens(
        db,
        user_id,
        "instagram",
        access_token=access_token,
        refresh_token=None,
        token_expires_at=_expires_at_from_seconds(token_payload.get("expires_in")),
        account_label=f"@{default['username']}",
        metadata=metadata,
    )


def _resolve_instagram_context(
    metadata: dict[str, Any],
    account_access_token: str,
    *,
    instagram_id: Optional[str] = None,
) -> tuple[str, str, str, str]:
    accounts = metadata.get("instagram_accounts") or []
    target_id = instagram_id or metadata.get("default_instagram_id")
    if not target_id:
        raise ValueError("No Instagram account selected")

    match = next((a for a in accounts if str(a.get("id")) == str(target_id)), None)
    if not match:
        raise ValueError("Instagram account not found in connected account")

    # Preserve publishing for connections created by the older Facebook Page
    # flow until those users reconnect through Unified Login.
    legacy_page_token = match.get("page_access_token") or metadata.get(
        "default_page_access_token"
    )
    if legacy_page_token:
        return (
            str(match["id"]),
            str(match.get("username") or match["id"]),
            str(legacy_page_token),
            "facebook",
        )

    # Unified Login + Facebook Page-linked tokens publish via graph.facebook.com.
    auth_method = str(metadata.get("auth_method") or "")
    api_source = "facebook" if auth_method in {"unified_login", "facebook"} else "instagram"
    return (
        str(match["id"]),
        str(match.get("username") or match["id"]),
        account_access_token,
        api_source,
    )


async def get_valid_instagram_context(
    db: Session,
    user_id: int,
    *,
    instagram_id: Optional[str] = None,
) -> tuple[str, str, str, str]:
    account = get_user_social_account(db, user_id, "instagram")
    if not account:
        raise ValueError("Instagram account not connected")

    metadata = get_account_metadata(account)
    access_token = get_decrypted_access_token(account)
    auth_method = str(metadata.get("auth_method") or "")
    is_instagram_login = auth_method == "instagram_login"

    expires_at = account.token_expires_at
    if expires_at and expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    # Unified Login uses Business Integration system-user tokens (managed via
    # Meta's token APIs). Only legacy Instagram Login tokens refresh here.
    if is_instagram_login and expires_at and expires_at <= datetime.now(timezone.utc) + timedelta(days=7):
        refreshed = await refresh_long_lived_instagram_token(access_token)
        access_token = str(refreshed.get("access_token") or access_token)
        account = upsert_social_account_tokens(
            db,
            user_id,
            "instagram",
            access_token=access_token,
            refresh_token=None,
            token_expires_at=_expires_at_from_seconds(refreshed.get("expires_in")),
            account_label=account.account_label,
            metadata=metadata,
        )

    return _resolve_instagram_context(
        metadata,
        access_token,
        instagram_id=instagram_id,
    )


async def publish_instagram_image_post(
    ig_user_id: str,
    access_token: str,
    *,
    image_url: str,
    caption: str,
    api_source: str = "instagram",
) -> dict[str, Any]:
    post = instagram_graph_post if api_source == "instagram" else graph_post
    get = instagram_graph_get if api_source == "instagram" else graph_get

    container = await post(
        f"{ig_user_id}/media",
        access_token,
        data={"image_url": image_url, "caption": caption[:2200]},
    )
    creation_id = container.get("id")
    if not creation_id:
        raise ValueError("Instagram media container creation failed")

    for _ in range(10):
        status_payload = await get(
            str(creation_id),
            access_token,
            params={"fields": "status_code"},
        )
        status = status_payload.get("status_code")
        if status == "FINISHED":
            break
        if status == "ERROR":
            raise ValueError("Instagram media processing failed")
        await asyncio.sleep(2)

    return await post(
        f"{ig_user_id}/media_publish",
        access_token,
        data={"creation_id": creation_id},
    )


def set_default_instagram_account(
    db: Session,
    account: SocialAccount,
    instagram_id: str,
    username: str,
) -> SocialAccount:
    metadata = get_account_metadata(account)
    metadata["default_instagram_id"] = instagram_id
    metadata["default_username"] = username
    match = next(
        (a for a in (metadata.get("instagram_accounts") or []) if str(a.get("id")) == instagram_id),
        None,
    )
    if match:
        metadata["default_page_id"] = match.get("page_id")
        metadata["default_page_access_token"] = match.get("page_access_token")
    return update_social_account_metadata(db, account, metadata)


async def _wait_for_container(get, container_id: str, access_token: str, *, attempts: int = 15) -> None:
    for _ in range(attempts):
        status_payload = await get(
            str(container_id),
            access_token,
            params={"fields": "status_code"},
        )
        status = status_payload.get("status_code")
        if status == "FINISHED":
            return
        if status == "ERROR":
            raise ValueError("Instagram media processing failed")
        await asyncio.sleep(2)


async def publish_instagram_reel(
    ig_user_id: str,
    access_token: str,
    *,
    video_url: str,
    caption: str,
    api_source: str = "instagram",
) -> dict[str, Any]:
    """Publish a public MP4 URL as an Instagram Reel."""
    if not video_url or not str(video_url).startswith(("http://", "https://")):
        raise ValueError("A public video URL is required for Instagram Reels")

    post = instagram_graph_post if api_source == "instagram" else graph_post
    get = instagram_graph_get if api_source == "instagram" else graph_get

    container = await post(
        f"{ig_user_id}/media",
        access_token,
        data={
            "media_type": "REELS",
            "video_url": video_url,
            "caption": caption[:2200],
            "share_to_feed": "true",
        },
    )
    creation_id = container.get("id")
    if not creation_id:
        raise ValueError("Instagram Reel container creation failed")

    # Reels processing is slower than still images
    await _wait_for_container(get, str(creation_id), access_token, attempts=40)
    return await post(
        f"{ig_user_id}/media_publish",
        access_token,
        data={"creation_id": creation_id},
    )


async def publish_instagram_carousel_post(
    ig_user_id: str,
    access_token: str,
    *,
    image_urls: list[str],
    caption: str,
    api_source: str = "instagram",
) -> dict[str, Any]:
    """Publish 2-10 public image URLs as one Instagram carousel post."""
    urls = [u for u in image_urls if u][:10]
    if len(urls) < 2:
        raise ValueError("An Instagram carousel needs at least 2 images")
    post = instagram_graph_post if api_source == "instagram" else graph_post
    get = instagram_graph_get if api_source == "instagram" else graph_get

    children: list[str] = []
    for url in urls:
        item = await post(
            f"{ig_user_id}/media",
            access_token,
            data={"image_url": url, "is_carousel_item": "true"},
        )
        child_id = item.get("id")
        if not child_id:
            raise ValueError("Instagram carousel item creation failed")
        children.append(str(child_id))
    for child_id in children:
        await _wait_for_container(get, child_id, access_token)

    container = await post(
        f"{ig_user_id}/media",
        access_token,
        data={
            "media_type": "CAROUSEL",
            "children": ",".join(children),
            "caption": caption[:2200],
        },
    )
    creation_id = container.get("id")
    if not creation_id:
        raise ValueError("Instagram carousel container creation failed")
    await _wait_for_container(get, str(creation_id), access_token)
    return await post(
        f"{ig_user_id}/media_publish",
        access_token,
        data={"creation_id": creation_id},
    )
