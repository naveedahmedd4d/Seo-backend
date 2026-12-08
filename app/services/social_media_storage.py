"""Social/campaign image storage.

Files are written to local disk for fast reads, and mirrored into Postgres
(`social_media_blobs`) so Render redeploys do not wipe campaign/social graphics.
"""

from __future__ import annotations

import base64
import logging
import re
import uuid
from pathlib import Path
from typing import Optional

from fastapi import Request

from app.services.public_url import resolve_public_base_url

logger = logging.getLogger(__name__)

UPLOAD_DIR = Path(__file__).resolve().parent.parent.parent / "uploads" / "social"


def _safe_filename(filename: str) -> str:
    return re.sub(r"[^a-zA-Z0-9._-]", "", filename or "")


def _decode_image_bytes(image_base64: str) -> bytes:
    raw = image_base64.strip()
    if raw.startswith("data:"):
        raw = raw.split(",", 1)[-1]
    return base64.b64decode(raw)


def _persist_blob(filename: str, binary: bytes, *, content_type: str = "image/png") -> None:
    """Upsert durable copy in Postgres. Soft-fails so disk-only still works locally."""
    safe = _safe_filename(filename)
    if not safe or not binary:
        return
    try:
        from app.database import SessionLocal
        from app.models.social_media_blob import SocialMediaBlob

        db = SessionLocal()
        try:
            row = db.get(SocialMediaBlob, safe)
            if row is None:
                row = SocialMediaBlob(
                    filename=safe,
                    content=binary,
                    content_type=content_type,
                    byte_size=len(binary),
                )
                db.add(row)
            else:
                row.content = binary
                row.content_type = content_type
                row.byte_size = len(binary)
            db.commit()
        finally:
            db.close()
    except Exception as exc:
        logger.warning("Could not persist social media blob %s: %s", safe, exc)


def _load_blob_bytes(filename: str) -> Optional[tuple[bytes, str]]:
    safe = _safe_filename(filename)
    if not safe:
        return None
    try:
        from app.database import SessionLocal
        from app.models.social_media_blob import SocialMediaBlob

        db = SessionLocal()
        try:
            row = db.get(SocialMediaBlob, safe)
            if row is None or not row.content:
                return None
            return bytes(row.content), (row.content_type or "image/png")
        finally:
            db.close()
    except Exception as exc:
        logger.warning("Could not load social media blob %s: %s", safe, exc)
        return None


def _write_disk(filename: str, binary: bytes) -> Path:
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    path = UPLOAD_DIR / filename
    path.write_bytes(binary)
    return path


def save_png_base64(image_base64: str) -> str:
    """Decode base64 PNG, save to disk + DB, return filename."""
    binary = _decode_image_bytes(image_base64)
    if not binary.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("Only PNG images are supported for social post upload")

    filename = f"{uuid.uuid4().hex}.png"
    _write_disk(filename, binary)
    _persist_blob(filename, binary, content_type="image/png")
    return filename


def save_image_base64(image_base64: str) -> str:
    """Accept PNG/JPEG/WebP/GIF, normalize to PNG on disk + DB, return filename."""
    binary = _decode_image_bytes(image_base64)
    if binary.startswith(b"\x89PNG\r\n\x1a\n"):
        png_bytes = binary
    else:
        from io import BytesIO

        from PIL import Image

        try:
            image = Image.open(BytesIO(binary))
            if image.mode not in ("RGB", "RGBA"):
                image = image.convert("RGBA" if "A" in image.getbands() else "RGB")
            buffer = BytesIO()
            image.save(buffer, format="PNG")
            png_bytes = buffer.getvalue()
        except Exception as exc:
            raise ValueError("Upload a PNG, JPEG, WebP, or GIF image") from exc

    filename = f"{uuid.uuid4().hex}.png"
    _write_disk(filename, png_bytes)
    _persist_blob(filename, png_bytes, content_type="image/png")
    return filename


def public_image_url(filename: str, request: Optional[Request] = None) -> str:
    base = resolve_public_base_url(request)
    safe_name = _safe_filename(filename)
    return f"{base}/api/social-post/media/{safe_name}"


def media_exists(filename: str) -> bool:
    """True when the file is on disk or recoverable from Postgres."""
    safe = _safe_filename(filename)
    if not safe:
        return False
    path = UPLOAD_DIR / safe
    if path.is_file():
        return True
    return _load_blob_bytes(safe) is not None


def load_media_bytes(filename: str) -> bytes:
    """Return PNG bytes from disk or Postgres. Raises FileNotFoundError."""
    safe = _safe_filename(filename)
    if not safe:
        raise FileNotFoundError("Invalid media path")
    path = UPLOAD_DIR / safe
    if path.is_file():
        return path.read_bytes()
    loaded = _load_blob_bytes(safe)
    if loaded is None:
        raise FileNotFoundError("Media file not found")
    binary, _ctype = loaded
    try:
        _write_disk(safe, binary)
    except Exception as exc:
        logger.info("Could not rehydrate media %s to disk: %s", safe, exc)
    return binary


def resolve_media_path(filename: str) -> Path:
    """Resolve a local path, rehydrating from Postgres when the disk file is gone."""
    safe_name = _safe_filename(filename)
    path = (UPLOAD_DIR / safe_name).resolve()
    if UPLOAD_DIR.resolve() not in path.parents and path != UPLOAD_DIR.resolve():
        raise FileNotFoundError("Invalid media path")
    if path.is_file():
        return path
    loaded = _load_blob_bytes(safe_name)
    if loaded is None:
        raise FileNotFoundError("Media file not found")
    binary, _ctype = loaded
    return _write_disk(safe_name, binary).resolve()
