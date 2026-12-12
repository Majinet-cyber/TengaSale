"""KYC image processing (master brief §8).

One server pipeline for every KYC photo, whether it arrived from the camera
canvas, the gallery picker or the multipart fallback:

1. Allow only the three named slots and real image content (decoded, not the
   client's content-type), within byte and pixel limits.
2. Apply EXIF orientation exactly once (``ImageOps.exif_transpose`` handles
   tags 1–8, mirrored ones included; a canvas export carries no tag, so it is
   left as drawn).
3. Require the shape the slot needs: ID front/back landscape (wider than tall),
   customer photo portrait (taller than wide). A sideways ID is refused with a
   clear message instead of being silently rotated, because a blind rotation
   can turn text upside down.
4. Re-encode as JPEG without metadata (no GPS, no orientation tag), under a
   random filename so customer names in device filenames are never stored.

A decode failure raises ``KYCImageError``; the raw upload is never stored.
"""

from __future__ import annotations

import io
import logging
import uuid

from django.core.files.base import ContentFile
from PIL import Image, ImageOps, UnidentifiedImageError

logger = logging.getLogger(__name__)

KYC_ID_FIELDS = frozenset({"id_front_image", "id_back_image"})
KYC_SELFIE_FIELDS = frozenset({"customer_face_image"})
KYC_PROCESSED_FIELDS = KYC_ID_FIELDS | KYC_SELFIE_FIELDS

MAX_UPLOAD_BYTES = 15 * 1024 * 1024
MAX_PIXELS = 50_000_000            # well above a 48 MP phone photo, far below a decompression bomb
MAX_OUTPUT_LONG_SIDE = 2400        # keeps ID text readable at zoom without storing 12 MP files
MIN_ID_WIDTH = 640
MIN_FACE_HEIGHT = 480
ACCEPTED_FORMATS = {"JPEG": "JPEG", "PNG": "PNG", "WEBP": "WebP", "MPO": "JPEG"}

FIELD_LABELS = {
    "id_front_image": "ID front",
    "id_back_image": "ID back",
    "customer_face_image": "customer photo",
}


class KYCImageError(ValueError):
    """The upload cannot be stored; the message is safe to show the merchant."""


def _open_verified(uploaded_file) -> Image.Image:
    size = getattr(uploaded_file, "size", None)
    if size is not None and size > MAX_UPLOAD_BYTES:
        raise KYCImageError("This photo is larger than 15 MB. Take the photo again or choose a smaller file.")
    try:
        uploaded_file.seek(0)
        probe = Image.open(uploaded_file)
        fmt = probe.format
        probe.verify()  # structural check; the object cannot be used afterwards
        uploaded_file.seek(0)
        image = Image.open(uploaded_file)
        if image.width * image.height > MAX_PIXELS:
            raise KYCImageError("This photo has too many pixels to process. Take the photo again.")
        image.load()
    except KYCImageError:
        raise
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, SyntaxError, ValueError):
        raise KYCImageError(
            "This file is not a photo Tenga can read. Upload a JPEG, PNG or WebP image, "
            "or take the photo with the camera."
        ) from None
    if fmt not in ACCEPTED_FORMATS:
        raise KYCImageError(
            f"{fmt or 'This'} images are not supported here. Upload a JPEG, PNG or WebP image, "
            "or take the photo with the camera."
        )
    return image


def _flatten(image: Image.Image) -> Image.Image:
    if image.mode in ("RGBA", "LA") or (image.mode == "P" and "transparency" in image.info):
        rgba = image.convert("RGBA")
        background = Image.new("RGB", rgba.size, (255, 255, 255))
        background.paste(rgba, mask=rgba.getchannel("A"))
        return background
    if image.mode not in ("RGB", "L"):
        return image.convert("RGB")
    return image


def check_shape(field_name: str, width: int, height: int) -> None:
    label = FIELD_LABELS.get(field_name, "photo")
    if field_name in KYC_ID_FIELDS:
        if width <= height:
            raise KYCImageError(
                f"The {label} photo is upright or sideways. Hold the card horizontally inside the frame "
                "so the text reads left to right, or rotate the photo before using it."
            )
        if width < MIN_ID_WIDTH:
            raise KYCImageError(f"The {label} photo is too small to read. Move closer and take it again.")
    elif field_name in KYC_SELFIE_FIELDS:
        if height <= width:
            raise KYCImageError("The customer photo must be upright (taller than wide). Take it again in the portrait frame.")
        if height < MIN_FACE_HEIGHT:
            raise KYCImageError("The customer photo is too small. Move closer and take it again.")


def process_kyc_upload(uploaded_file, field_name: str):
    """Validate, orient once, check shape and re-encode. Raises KYCImageError."""
    if field_name not in KYC_PROCESSED_FIELDS:
        raise KYCImageError("Unknown photo slot.")
    if not uploaded_file:
        raise KYCImageError("No photo was received.")

    image = _open_verified(uploaded_file)
    image = ImageOps.exif_transpose(image)  # orientation applied exactly once; tag removed
    image = _flatten(image)
    check_shape(field_name, image.width, image.height)

    long_side = max(image.size)
    if long_side > MAX_OUTPUT_LONG_SIDE:
        scale = MAX_OUTPUT_LONG_SIDE / long_side
        image = image.resize((round(image.width * scale), round(image.height * scale)), Image.Resampling.LANCZOS)

    buffer = io.BytesIO()
    quality = 92 if field_name in KYC_ID_FIELDS else 88
    # No exif= argument: the output carries no GPS, camera or orientation metadata.
    image.save(buffer, format="JPEG", quality=quality, optimize=True)
    buffer.seek(0)
    slug = field_name.replace("_image", "").replace("_", "-")
    return ContentFile(buffer.read(), name=f"{slug}-{uuid.uuid4().hex[:16]}.jpg")
