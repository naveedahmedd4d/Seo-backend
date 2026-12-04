import base64
import re
import uuid
from pathlib import Path
from typing import Optional

from fastapi import Request

from app.services.public_url import resolve_public_base_url

UPLOAD_DIR = Path(__file__).resolve().parent.parent.parent / "uploads" / "social"


def _decode_image_bytes(image_base64: str) -> bytes:
    raw = image_base64.strip()
    if raw.startswith("data:"):
        raw = raw.split(",", 1)[-1]
    return base64.b64decode(raw)


def save_png_base64(image_base64: str) -> str:
    """Decode base64 PNG, save to disk, return filename."""
    binary = _decode_image_bytes(image_base64)
    if not binary.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("Only PNG images are supported for social post upload")

    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    filename = f"{uuid.uuid4().hex}.png"
    path = UPLOAD_DIR / filename
    path.write_bytes(binary)
    return filename


def save_image_base64(image_base64: str) -> str:
    """Accept PNG/JPEG/WebP/GIF, normalize to PNG on disk, return filename."""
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

    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    filename = f"{uuid.uuid4().hex}.png"
    (UPLOAD_DIR / filename).write_bytes(png_bytes)
    return filename


def public_image_url(filename: str, request: Optional[Request] = None) -> str:
    base = resolve_public_base_url(request)
    safe_name = re.sub(r"[^a-zA-Z0-9._-]", "", filename)
    return f"{base}/api/social-post/media/{safe_name}"


def resolve_media_path(filename: str) -> Path:
    safe_name = re.sub(r"[^a-zA-Z0-9._-]", "", filename)
    path = (UPLOAD_DIR / safe_name).resolve()
    if UPLOAD_DIR.resolve() not in path.parents and path != UPLOAD_DIR.resolve():
        raise FileNotFoundError("Invalid media path")
    if not path.is_file():
        raise FileNotFoundError("Media file not found")
    return path
