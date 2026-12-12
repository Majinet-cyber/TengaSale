"""Synthetic KYC images for tests. Never real documents or faces.

Each card is drawn from shapes and the words "SAMPLE — NOT VALID", with a
coloured marker in the top-left corner so a test can prove the stored file is
upright and unmirrored by sampling pixels.
"""
from __future__ import annotations

import io

from PIL import Image, ImageDraw

CARD_SIZE = (1012, 638)   # 1.586 : 1, the ID-1 card ratio
FACE_SIZE = (600, 800)    # 3 : 4 portrait
MARKER = (220, 30, 30)    # red block = top-left of the upright image


def synthetic_card(side: str = "front", size=CARD_SIZE) -> Image.Image:
    image = Image.new("RGB", size, (236, 242, 248))
    draw = ImageDraw.Draw(image)
    w, h = size
    draw.rectangle([0, 0, w // 6, h // 5], fill=MARKER)
    draw.rectangle([w // 20, h // 3, w // 3, h - h // 8], outline=(60, 70, 90), width=4)
    for i in range(5):
        y = h // 3 + i * h // 10
        draw.rectangle([w // 2 - 40, y, w - w // 10, y + h // 30], fill=(120, 130, 150))
    draw.text((w // 2 - 40, h // 10), f"SAMPLE - NOT VALID ({side.upper()})", fill=(20, 20, 20))
    return image


def synthetic_face(size=FACE_SIZE) -> Image.Image:
    image = Image.new("RGB", size, (230, 226, 220))
    draw = ImageDraw.Draw(image)
    w, h = size
    draw.rectangle([0, 0, w // 6, h // 8], fill=MARKER)
    draw.ellipse([w // 3, h // 5, 2 * w // 3, h // 2], fill=(150, 120, 100))
    draw.rectangle([w // 5, h // 2 + 20, 4 * w // 5, h], fill=(70, 90, 120))
    draw.text((w // 4, h - 40), "SAMPLE - NOT VALID", fill=(255, 255, 255))
    return image


def encode(image: Image.Image, fmt: str = "JPEG", exif_orientation: int | None = None) -> bytes:
    buffer = io.BytesIO()
    kwargs = {}
    if exif_orientation:
        exif = Image.Exif()
        exif[0x0112] = exif_orientation
        kwargs["exif"] = exif.tobytes()
    image.save(buffer, format=fmt, **kwargs)
    return buffer.getvalue()


# How a camera stores an upright scene for each EXIF orientation: the inverse
# of the transform a viewer applies. exif_transpose(stored) == upright.
_STORE_FOR_ORIENTATION = {
    1: [],
    2: [Image.Transpose.FLIP_LEFT_RIGHT],
    3: [Image.Transpose.ROTATE_180],
    4: [Image.Transpose.FLIP_TOP_BOTTOM],
    5: [Image.Transpose.TRANSPOSE],
    6: [Image.Transpose.ROTATE_90],
    7: [Image.Transpose.TRANSVERSE],
    8: [Image.Transpose.ROTATE_270],
}


def as_camera_stored(upright: Image.Image, orientation: int) -> Image.Image:
    stored = upright
    for op in _STORE_FOR_ORIENTATION[orientation]:
        stored = stored.transpose(op)
    return stored


def upload(name: str, image: Image.Image, fmt: str = "JPEG", exif_orientation: int | None = None):
    from django.core.files.uploadedfile import SimpleUploadedFile

    content_type = {"JPEG": "image/jpeg", "PNG": "image/png", "WEBP": "image/webp"}[fmt]
    return SimpleUploadedFile(name, encode(image, fmt, exif_orientation), content_type=content_type)


def upload_for_field(field_or_name: str):
    """A correctly shaped synthetic image for a slot (by field name or a filename hint)."""
    key = field_or_name.lower()
    if "face" in key or "selfie" in key:
        return upload(field_or_name if "." in field_or_name else "face.jpg", synthetic_face())
    side = "back" if "back" in key else "front"
    return upload(field_or_name if "." in field_or_name else f"{side}.jpg", synthetic_card(side))
