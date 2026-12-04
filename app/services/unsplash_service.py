"""Unsplash photo search for social / campaign graphics (free license)."""

from __future__ import annotations

import logging
from typing import Any, List, Optional

import httpx

from app.config import settings
from app.services.http_ssl import httpx_verify

logger = logging.getLogger(__name__)

UNSPLASH_SEARCH_URL = "https://api.unsplash.com/search/photos"


class UnsplashError(Exception):
    """Unsplash API request failed."""


def _normalize_results(payload: dict[str, Any], *, num_results: int) -> List[dict[str, Any]]:
    raw = payload.get("results")
    if not isinstance(raw, list):
        return []

    out: List[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        urls = item.get("urls") if isinstance(item.get("urls"), dict) else {}
        full = (
            (urls.get("regular") or urls.get("full") or urls.get("raw") or "")
            if isinstance(urls, dict)
            else ""
        )
        if not isinstance(full, str) or not full.strip().startswith(("http://", "https://")):
            continue
        full = full.strip()
        thumb_raw = urls.get("small") or urls.get("thumb") or full
        thumb = thumb_raw.strip() if isinstance(thumb_raw, str) else full
        title = (
            item.get("description")
            or item.get("alt_description")
            or ""
        )
        user = item.get("user") if isinstance(item.get("user"), dict) else {}
        photographer = str(user.get("name") or "").strip()
        source = f"Unsplash / {photographer}" if photographer else "Unsplash"
        out.append(
            {
                "title": str(title or photographer or "Unsplash photo"),
                "link": full,
                "original": full,
                "thumbnail": thumb if thumb.startswith(("http://", "https://")) else full,
                "source": source,
            }
        )
        if num_results > 0 and len(out) >= num_results:
            break
    return out


async def search_images(
    keyword: str,
    num_results: int = 10,
    *,
    api_key: Optional[str] = None,
    orientation: Optional[str] = None,
) -> List[dict[str, Any]]:
    """Search Unsplash photos. Requires an Access Key (Client-ID)."""
    query = (keyword or "").strip()
    if not query:
        raise UnsplashError("Search query is required")

    key = (api_key or getattr(settings, "unsplash_access_key", None) or "").strip()
    if not key:
        raise UnsplashError("Unsplash Access Key is required")

    per_page = max(1, min(int(num_results or 10), 30))
    params: dict[str, Any] = {"query": query, "per_page": per_page}
    if orientation in ("landscape", "portrait", "squarish"):
        params["orientation"] = orientation

    headers = {
        "Authorization": f"Client-ID {key}",
        "Accept": "application/json",
        "Accept-Version": "v1",
    }

    async with httpx.AsyncClient(timeout=45.0, verify=httpx_verify()) as client:
        response = await client.get(UNSPLASH_SEARCH_URL, params=params, headers=headers)

    if response.status_code >= 400:
        detail = ""
        try:
            body = response.json()
            if isinstance(body, dict):
                errs = body.get("errors")
                if isinstance(errs, list) and errs:
                    detail = "; ".join(str(e) for e in errs)
                else:
                    detail = str(body.get("error") or body.get("detail") or "")
        except Exception:  # noqa: BLE001
            detail = (response.text or "")[:200]
        suffix = f": {detail}" if detail else ""
        raise UnsplashError(f"Unsplash search failed ({response.status_code}){suffix}")

    try:
        payload = response.json()
    except Exception as exc:  # noqa: BLE001
        raise UnsplashError("Unsplash returned invalid JSON") from exc
    if not isinstance(payload, dict):
        raise UnsplashError("Unsplash response was not an object")

    return _normalize_results(payload, num_results=num_results)
