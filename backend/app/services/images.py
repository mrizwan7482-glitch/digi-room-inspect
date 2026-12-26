from __future__ import annotations

import hashlib
import io
from dataclasses import dataclass
from pathlib import Path

from fastapi import status
from PIL import Image, ImageDraw, ImageFont, ImageOps, UnidentifiedImageError

from app.core.config import get_settings
from app.core.errors import AppError

ALLOWED_MIME_TYPES = {"image/jpeg", "image/jpg"}

_FONT_CANDIDATES = (
    # Windows
    r"C:\Windows\Fonts\segoeuib.ttf",
    r"C:\Windows\Fonts\arialbd.ttf",
    r"C:\Windows\Fonts\arial.ttf",
    # Linux / Docker
    "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
)


def _load_watermark_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for path in _FONT_CANDIDATES:
        if Path(path).is_file():
            try:
                return ImageFont.truetype(path, size=size)
            except OSError:
                continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def _apply_timestamp_watermark(img: Image.Image, text: str) -> Image.Image:
    """Burn a crisp, readable timestamp/room strip onto the bottom of the image."""
    clean = " ".join(text.split())
    if not clean:
        return img
    w, h = img.size
    font_size = max(16, min(32, int(w * 0.026)))
    font = _load_watermark_font(font_size)

    base = img.convert("RGBA")
    overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)

    pad_x = max(10, int(font_size * 0.65))
    pad_y = max(6, int(font_size * 0.45))

    # Shrink font slightly if text is wider than image width
    bbox = draw.textbbox((0, 0), clean, font=font)
    text_w = bbox[2] - bbox[0]
    while text_w + pad_x * 2 > w and font_size > 11:
        font_size -= 2
        font = _load_watermark_font(font_size)
        bbox = draw.textbbox((0, 0), clean, font=font)
        text_w = bbox[2] - bbox[0]

    text_h = bbox[3] - bbox[1]
    bar_h = text_h + pad_y * 2
    y0 = max(0, h - bar_h)

    draw.rectangle([(0, y0), (w, h)], fill=(15, 23, 42, 185))
    draw.text((pad_x, y0 + pad_y - bbox[1]), clean, font=font, fill=(255, 255, 255, 245))

    return Image.alpha_composite(base, overlay).convert("RGB")


@dataclass(frozen=True)
class ProcessedImage:
    full_bytes: bytes
    thumb_bytes: bytes
    width: int
    height: int
    digest: str


def process_uploaded_photo(
    raw_bytes: bytes,
    content_type: str | None,
    *,
    watermark_text: str | None = None,
) -> ProcessedImage:
    settings = get_settings()
    if not raw_bytes:
        raise AppError("EMPTY_FILE", "Photo file is empty", status.HTTP_422_UNPROCESSABLE_ENTITY)
    if len(raw_bytes) > settings.max_photo_bytes:
        raise AppError(
            "FILE_TOO_LARGE",
            f"Photo exceeds the {settings.max_photo_bytes // (1024 * 1024)} MiB limit",
            status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
        )
    if content_type and content_type.lower().split(";")[0].strip() not in ALLOWED_MIME_TYPES:
        raise AppError(
            "UNSUPPORTED_MEDIA_TYPE",
            "Only JPEG photos are accepted",
            status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
        )
    # Basic magic byte check for JPEG (FFD8FF)
    if len(raw_bytes) < 3 or raw_bytes[:3] != b"\xff\xd8\xff":
        raise AppError(
            "UNSUPPORTED_MEDIA_TYPE",
            "File content is not a valid JPEG image",
            status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
        )

    # Set Pillow decompression bomb guard
    Image.MAX_IMAGE_PIXELS = settings.max_photo_pixels
    try:
        with Image.open(io.BytesIO(raw_bytes)) as img:
            if img.format != "JPEG":
                raise AppError(
                    "UNSUPPORTED_MEDIA_TYPE",
                    "Only JPEG images are supported",
                    status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                )
            w, h = img.size
            if w <= 0 or h <= 0 or (w * h) > settings.max_photo_pixels:
                raise AppError(
                    "INVALID_IMAGE",
                    "Photo dimensions exceed safety limits",
                    status.HTTP_422_UNPROCESSABLE_ENTITY,
                )
            img.load()
            normalized = ImageOps.exif_transpose(img).convert("RGB")
    except AppError:
        raise
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, SyntaxError) as exc:
        raise AppError(
            "INVALID_IMAGE",
            "The uploaded image appears corrupted or unsupported",
            status.HTTP_422_UNPROCESSABLE_ENTITY,
        ) from exc

    # Cap longest side for full normalized image
    max_edge = settings.max_photo_edge
    full_img = normalized.copy()
    if max(full_img.size) > max_edge:
        full_img.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)

    # Compute duplicate-detection digest BEFORE applying timestamp watermark
    digest_buf = io.BytesIO()
    full_img.save(digest_buf, format="JPEG", quality=82, optimize=True)
    digest = hashlib.sha256(digest_buf.getvalue()).hexdigest()

    if watermark_text:
        full_img = _apply_timestamp_watermark(full_img, watermark_text)

    full_buf = io.BytesIO()
    full_img.save(full_buf, format="JPEG", quality=82, optimize=True)
    full_bytes = full_buf.getvalue()

    # Create clean report thumbnail (includes watermark)
    thumb_edge = settings.thumbnail_max_edge
    thumb_img = full_img.copy()
    if max(thumb_img.size) > thumb_edge:
        thumb_img.thumbnail((thumb_edge, thumb_edge), Image.Resampling.LANCZOS)

    thumb_buf = io.BytesIO()
    thumb_img.save(thumb_buf, format="JPEG", quality=75, optimize=True)
    thumb_bytes = thumb_buf.getvalue()

    return ProcessedImage(
        full_bytes=full_bytes,
        thumb_bytes=thumb_bytes,
        width=full_img.width,
        height=full_img.height,
        digest=digest,
    )
