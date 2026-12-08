"""Client + helpers for Reel Studio video generation."""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import logging
import re
import socket
from dataclasses import dataclass
from typing import Any, Optional
from urllib.parse import urlparse

import httpx
from sqlalchemy.orm import Session

from app.config import settings
from app.models.user import User
from app.models.user_llm_settings import UserLlmSettings
from app.services.http_ssl import httpx_verify, with_ssl_retry
from app.services.llm_settings_service import get_or_create_settings, resolve_api_key_optional
from app.services.platform_owner import is_platform_owner
from app.services.wordpress_service import decrypt_api_key

logger = logging.getLogger(__name__)

DEFAULT_REEL_API_BASE_URL = "https://reel-studio-gamma-two.vercel.app/api/v1"
SIGNATURE_HEADER = "X-ReelStudio-Signature"


class ReelStudioError(Exception):
    """Raised when Reel Studio credentials or API calls fail."""


@dataclass(frozen=True)
class ReelStudioCredentials:
    api_key: str
    agency_id: str
    base_url: str


def _ip_is_public(ip: ipaddress._BaseAddress) -> bool:
    return not (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
    )


def _hostname_allowed(hostname: str) -> bool:
    host = (hostname or "").strip().lower().rstrip(".")
    if not host or host == "localhost" or host.endswith(".localhost") or host.endswith(".local"):
        return False
    try:
        return _ip_is_public(ipaddress.ip_address(host))
    except ValueError:
        return True


def assert_public_base_url(base_url: str) -> None:
    host = (urlparse(base_url).hostname or "").strip().lower()
    if not host or not _hostname_allowed(host):
        raise ReelStudioError("Reel Studio base URL host is not allowed")
    try:
        infos = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise ReelStudioError("Reel Studio base URL host could not be resolved") from exc
    if not infos:
        raise ReelStudioError("Reel Studio base URL host could not be resolved")
    for info in infos:
        try:
            ip = ipaddress.ip_address(info[4][0])
        except ValueError as exc:
            raise ReelStudioError("Reel Studio base URL resolved to an invalid address") from exc
        if not _ip_is_public(ip):
            raise ReelStudioError("Reel Studio base URL resolved to a private address")


def normalize_base_url(raw: Optional[str]) -> str:
    value = (raw or "").strip().rstrip("/")
    if not value:
        return DEFAULT_REEL_API_BASE_URL
    if not value.startswith(("http://", "https://")):
        value = f"https://{value}"
    parsed = urlparse(value)
    if not parsed.netloc:
        raise ValueError("Enter a valid Reel Studio base URL")
    host = (parsed.hostname or "").strip().lower()
    if not _hostname_allowed(host):
        raise ValueError("Reel Studio base URL host is not allowed")
    # Accept either origin or full /api/v1 path
    path = (parsed.path or "").rstrip("/")
    if path.endswith("/api/v1"):
        return f"{parsed.scheme}://{parsed.netloc}{path}"
    if path in ("", "/"):
        return f"{parsed.scheme}://{parsed.netloc}/api/v1"
    return f"{parsed.scheme}://{parsed.netloc}{path}"


def normalize_website_url(raw: Optional[str]) -> Optional[str]:
    value = (raw or "").strip()
    if not value:
        return None
    if not value.startswith(("http://", "https://")):
        value = f"https://{value}"
    return value[:1024]


def resolve_reel_credentials(db: Session, user: User) -> ReelStudioCredentials:
    row = get_or_create_settings(db, user.id)
    api_key = resolve_api_key_optional(db, user, "reel")
    if not api_key:
        raise ReelStudioError("Add your Reel Studio API key in Settings → Automation")

    owner = is_platform_owner(user)
    agency_id = (getattr(row, "reel_agency_id", None) or "").strip()
    if not agency_id and owner:
        agency_id = (getattr(settings, "reel_agency_id", None) or "").strip()
    if not agency_id:
        raise ReelStudioError("Add your Reel Studio Agency ID in Settings → Automation")

    raw_base = getattr(row, "reel_api_base_url", None)
    if not raw_base and owner:
        raw_base = getattr(settings, "reel_api_base_url", None)
    try:
        base_url = normalize_base_url(raw_base)
    except ValueError as exc:
        raise ReelStudioError(str(exc)) from exc

    return ReelStudioCredentials(api_key=api_key, agency_id=agency_id, base_url=base_url)


def is_reel_configured(db: Session, user: User) -> bool:
    try:
        resolve_reel_credentials(db, user)
        return True
    except ReelStudioError:
        return False


def signature_secret_from_api_key(api_key: str) -> str:
    """HMAC key = SHA256 hex digest of the API key (per Reel Studio docs)."""
    return hashlib.sha256(api_key.encode("utf-8")).hexdigest()


def build_callback_signature(raw_body: bytes, api_key: str) -> str:
    secret = signature_secret_from_api_key(api_key)
    digest = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def verify_callback_signature(raw_body: bytes, header_value: Optional[str], api_key: str) -> bool:
    if not header_value or not api_key:
        return False
    expected = build_callback_signature(raw_body, api_key)
    provided = header_value.strip()
    if provided.startswith("sha256="):
        return hmac.compare_digest(expected, provided)
    # Allow bare hex for resilience
    bare = expected.removeprefix("sha256=")
    return hmac.compare_digest(bare, provided)


def _auth_headers(api_key: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {api_key}",
        "Accept": "application/json",
        "Content-Type": "application/json",
    }


async def list_forms(credentials: ReelStudioCredentials) -> dict[str, Any]:
    assert_public_base_url(credentials.base_url)
    url = f"{credentials.base_url}/agencies/{credentials.agency_id}/forms"

    async def _get() -> httpx.Response:
        async with httpx.AsyncClient(timeout=45.0, verify=httpx_verify()) as client:
            return await client.get(url, headers=_auth_headers(credentials.api_key))

    response = await with_ssl_retry(_get)
    if response.status_code >= 400:
        logger.error("Reel Studio list forms failed: %s", response.text[:500])
        raise ReelStudioError(
            f"Reel Studio forms request failed ({response.status_code})"
        )
    data = response.json()
    return data if isinstance(data, dict) else {"forms": data}


async def create_video(
    credentials: ReelStudioCredentials,
    *,
    design: dict[str, Any],
    callback_url: str,
    website_url: str,
) -> dict[str, Any]:
    assert_public_base_url(credentials.base_url)
    url = f"{credentials.base_url}/videos"
    payload = {
        "agencyId": credentials.agency_id,
        "design": design,
        "callbackUrl": callback_url,
        "websiteUrl": website_url,
    }

    async def _post() -> httpx.Response:
        async with httpx.AsyncClient(timeout=60.0, verify=httpx_verify()) as client:
            return await client.post(
                url,
                headers=_auth_headers(credentials.api_key),
                json=payload,
            )

    response = await with_ssl_retry(_post)
    if response.status_code not in (200, 201, 202):
        logger.error("Reel Studio create video failed: %s", response.text[:800])
        detail = response.text[:300]
        raise ReelStudioError(
            f"Reel Studio could not start the video ({response.status_code}): {detail}"
        )
    data = response.json()
    if not isinstance(data, dict):
        raise ReelStudioError("Unexpected Reel Studio create response")
    return data


async def get_video(credentials: ReelStudioCredentials, video_id: str) -> dict[str, Any]:
    assert_public_base_url(credentials.base_url)
    url = f"{credentials.base_url}/videos/{video_id}"

    async def _get() -> httpx.Response:
        async with httpx.AsyncClient(timeout=45.0, verify=httpx_verify()) as client:
            return await client.get(url, headers=_auth_headers(credentials.api_key))

    response = await with_ssl_retry(_get)
    if response.status_code >= 400:
        logger.error("Reel Studio get video failed: %s", response.text[:500])
        raise ReelStudioError(f"Reel Studio status request failed ({response.status_code})")
    data = response.json()
    if not isinstance(data, dict):
        raise ReelStudioError("Unexpected Reel Studio status response")
    return data


def extract_forms_design(forms_payload: dict[str, Any]) -> dict[str, Any]:
    """Pick a usable design object from agency forms response."""
    if isinstance(forms_payload.get("design"), dict):
        return dict(forms_payload["design"])

    forms = forms_payload.get("forms") or forms_payload.get("items") or forms_payload.get("data")
    if isinstance(forms, dict) and isinstance(forms.get("design"), dict):
        return dict(forms["design"])
    if isinstance(forms, list):
        for item in forms:
            if not isinstance(item, dict):
                continue
            if isinstance(item.get("design"), dict):
                return dict(item["design"])
            # Some APIs nest defaults at the top level of each form
            if any(k in item for k in ("brand", "scenes", "template", "voice")):
                return dict(item)
    # Whole payload may already be a design
    if any(k in forms_payload for k in ("brand", "scenes", "template", "voice")):
        return {k: v for k, v in forms_payload.items() if k not in ("forms", "items", "data")}
    return {}


def _brand_as_string(value: Any, *, fallback: str = "") -> str:
    """Reel Studio expects design.brand as a string (brand name), not an object."""
    if isinstance(value, str) and value.strip():
        return value.strip()[:200]
    if isinstance(value, dict):
        for key in ("name", "brand", "label", "title"):
            candidate = value.get(key)
            if isinstance(candidate, str) and candidate.strip():
                return candidate.strip()[:200]
    return (fallback or "").strip()[:200]


def _voice_as_object(value: Any) -> dict[str, Any]:
    """Reel Studio expects design.voice as an object, not a plain string."""
    if isinstance(value, dict):
        return dict(value)
    if isinstance(value, str) and value.strip():
        return {"tone": value.strip()[:255], "description": value.strip()[:1000]}
    return {}


def normalize_tags(values: Any, *, limit: int = 20) -> list[str]:
    """Normalize hashtags / tags to bare words (no #), deduped, max `limit`."""
    raw_items: list[Any]
    if values is None:
        return []
    if isinstance(values, str):
        raw_items = re.split(r"[\s,]+", values)
    elif isinstance(values, list):
        raw_items = values
    else:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for raw in raw_items:
        tag = re.sub(r"[^\w]", "", str(raw).lstrip("#"))
        if not tag:
            continue
        key = tag.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(tag[:60])
        if len(out) >= limit:
            break
    return out


def tags_from_design(design: Optional[dict[str, Any]]) -> list[str]:
    if not isinstance(design, dict):
        return []
    return normalize_tags(design.get("tags") or design.get("hashtags"))


def format_caption_with_tags(caption: str, tags: list[str]) -> str:
    text = (caption or "").strip()
    cleaned = normalize_tags(tags)
    if not cleaned:
        return text
    tag_line = " ".join(f"#{t}" for t in cleaned)
    # Avoid duplicating tags already present in the caption body.
    missing = [t for t in cleaned if f"#{t.lower()}" not in text.lower()]
    if not missing:
        return text
    tag_line = " ".join(f"#{t}" for t in missing)
    return f"{text}\n\n{tag_line}".strip() if text else tag_line


_STOPWORDS = {
    "a",
    "an",
    "and",
    "the",
    "to",
    "for",
    "of",
    "in",
    "on",
    "with",
    "your",
    "our",
    "from",
    "this",
    "that",
    "is",
    "are",
    "be",
    "by",
    "at",
    "or",
    "as",
    "it",
    "we",
    "you",
    "how",
    "why",
    "what",
    "when",
}


def fallback_reel_tags(
    title: str,
    brief: str = "",
    brand_name: str = "",
    *,
    limit: int = 8,
) -> list[str]:
    """Tokenize title/brief/brand into clean hashtag candidates when LLM is unavailable."""
    candidates: list[str] = []
    if brand_name:
        brand_tag = re.sub(r"[^\w]", "", brand_name)
        if brand_tag and len(brand_tag) >= 3:
            candidates.append(brand_tag)
    chunks = [title or "", brief or ""]
    for chunk in chunks:
        for word in re.findall(r"[A-Za-z0-9]+", chunk):
            if len(word) < 3:
                continue
            if word.lower() in _STOPWORDS:
                continue
            candidates.append(word)
    # Always keep platform tags even when title produces many tokens.
    content_limit = max(limit - 2, 1)
    base = normalize_tags(candidates, limit=content_limit)
    return normalize_tags(base + ["shorts", "reels"], limit=limit)


async def suggest_reel_tags(
    title: str,
    brief: str = "",
    brand_name: str = "",
    *,
    limit: int = 10,
) -> list[str]:
    """LLM-suggested Shorts/Reels hashtags; falls back to title/brand tokens."""
    fallback = fallback_reel_tags(title, brief, brand_name, limit=limit)
    prompt = f"""Suggest hashtags for a short-form vertical video (YouTube Shorts / Instagram Reels / Facebook Reels).

Brand: {brand_name or "unknown"}
Title: {title}
Brief: {brief or "(none)"}

Rules:
- Return 5 to {limit} relevant hashtags.
- No # characters.
- Prefer specific, searchable tags over generic spam.
- Never invent brand claims or competitor names.

Return JSON only: {{"tags": ["tagOne", "tagTwo"]}}"""
    try:
        from app.services.openrouter_service import generate_content, has_usable_llm_key

        if not has_usable_llm_key():
            return fallback
        raw = await generate_content(
            prompt,
            max_tokens=400,
            temperature=0.7,
            system="You write social video hashtags. Return only JSON.",
            timeout_seconds=45.0,
        )
    except Exception as exc:
        logger.info("Reel tag suggestion LLM failed: %s", exc)
        return fallback

    data = None
    if raw:
        match = re.search(r"\{.*\}", raw, re.DOTALL)
        if match:
            try:
                import json

                parsed = json.loads(match.group(0))
                if isinstance(parsed, dict):
                    data = parsed
            except Exception:
                data = None
    auto = normalize_tags(
        (data or {}).get("tags") or (data or {}).get("hashtags"),
        limit=limit,
    )
    return auto or fallback


def merge_manual_and_auto_tags(
    manual: Any,
    auto: Any,
    *,
    limit: int = 20,
) -> list[str]:
    """Prefer user tags, then fill remaining slots from auto suggestions."""
    return normalize_tags(
        list(normalize_tags(manual, limit=limit)) + list(normalize_tags(auto, limit=limit)),
        limit=limit,
    )


def merge_brand_into_design(
    design: dict[str, Any],
    *,
    website_url: str,
    title: str,
    brief: str,
    brand_draft: Optional[dict[str, Any]] = None,
    tags: Optional[list[str]] = None,
    duration_seconds: Optional[int] = None,
) -> dict[str, Any]:
    """Enrich agency design defaults with website branding + title/brief.

    Reel Studio validates:
    - design.brand: string
    - design.voice: object
    - design.tags: string[] (when present)
    """
    merged = dict(design or {})
    draft = brand_draft or {}

    host_fallback = (urlparse(website_url).hostname or website_url).removeprefix("www.")
    brand_name = _brand_as_string(
        merged.get("brand"),
        fallback=_brand_as_string(draft.get("name_suggestion"), fallback=host_fallback),
    )
    merged["brand"] = brand_name

    voice = _voice_as_object(merged.get("voice"))
    if draft.get("brand_voice"):
        tone = str(draft["brand_voice"]).strip()[:255]
        if tone:
            voice.setdefault("tone", tone)
            voice.setdefault("description", tone)
    if draft.get("audience"):
        voice.setdefault("audience", str(draft["audience"]).strip()[:500])
    if voice:
        merged["voice"] = voice
    elif "voice" in merged:
        # Drop invalid string/null voice rather than sending a bad type.
        merged.pop("voice", None)

    merged_tags = normalize_tags(tags) or normalize_tags(
        merged.get("tags") or merged.get("hashtags")
    )
    if merged_tags:
        merged["tags"] = merged_tags
        merged["hashtags"] = merged_tags

    merged["websiteUrl"] = website_url
    cta = (draft.get("cta_url") or website_url or "").strip()
    if cta:
        merged["ctaUrl"] = cta[:1024]
    if draft.get("offer"):
        merged["offer"] = str(draft["offer"]).strip()[:2000]
    if draft.get("audience"):
        merged["audience"] = str(draft["audience"]).strip()[:2000]

    if title:
        merged["title"] = title[:200]
        merged["headline"] = title[:120]
    if brief:
        merged["brief"] = brief[:4000]
        merged["script"] = brief[:4000]
        if draft.get("brief") and not merged.get("description"):
            merged["description"] = str(draft["brief"])[:4000]
    if duration_seconds and duration_seconds > 0:
        merged["durationSeconds"] = int(duration_seconds)
        merged["duration"] = int(duration_seconds)
    return merged


def callback_url_for_api() -> str:
    base = (settings.api_public_url or "").rstrip("/")
    if not base:
        raise ReelStudioError("API_PUBLIC_URL is required for Reel Studio webhooks")
    return f"{base}/api/webhooks/reel-studio"


def find_api_key_for_user(db: Session, user_id: int) -> Optional[str]:
    row = db.query(UserLlmSettings).filter(UserLlmSettings.user_id == user_id).first()
    if row and row.reel_api_key:
        try:
            return decrypt_api_key(row.reel_api_key)
        except Exception:
            pass
    platform = (getattr(settings, "reel_api_key", None) or "").strip()
    return platform or None
