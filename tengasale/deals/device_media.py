"""Verified handset photography for the Tenga catalogue.

Every entry is a manufacturer image of that exact model, stored under
static/img/devices/ (served by WhiteNoise, no hotlinking). Provenance is recorded
here and in docs/ASSET_MANIFEST.md. A deal without a verified photo shows an
explicit "photo needed" state and cannot be published; we never substitute a
different model's picture or a generic illustration.

To add a model: download the manufacturer's product image, check the model (and
colour) against the manufacturer page, export WebP at 480 and 800 px wide into
static/img/devices/<key>-<width>.webp, then add an entry below.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from django.contrib.staticfiles.storage import staticfiles_storage

from .brand_utils import canonical_brand


@dataclass(frozen=True)
class DevicePhoto:
    key: str
    brand: str            # canonical brand (DeviceBrand naming)
    model_names: tuple    # normalized model names this photo is valid for
    alt: str
    width: int            # intrinsic size of the 800 variant
    height: int
    source_url: str
    source_page: str
    colour: str
    note: str = ""
    small_width: int = 480  # real pixel width of the "-480" file, for srcset descriptors

    def path(self, width: int = 800) -> str:
        return f"img/devices/{self.key}-{width}.webp"

    def url(self, width: int = 800) -> str:
        try:
            return staticfiles_storage.url(self.path(width))
        except (ValueError, OSError):
            from django.conf import settings
            return f"{settings.STATIC_URL.rstrip('/')}/{self.path(width)}"

    @property
    def src(self) -> str:
        return self.url(800)

    @property
    def srcset(self) -> str:
        return f"{self.url(480)} {self.small_width}w, {self.url(800)} {self.width}w"


DEVICE_PHOTOS = {
    photo.key: photo
    for photo in (
        DevicePhoto(
            key="samsung-galaxy-a17",
            brand="Samsung",
            model_names=("galaxy a17", "a17"),
            alt="Samsung Galaxy A17 in Light Blue, front and back",
            width=354, height=428, small_width=354,
            source_url="https://images.samsung.com/is/image/samsung/p6pim/africa_en/sm-a175flbcafb/gallery/africa-en-galaxy-a17-sm-a175-sm-a175flbcafb-549053901",
            source_page="https://www.samsung.com/africa_en/smartphones/galaxy-a/galaxy-a17-light-blue-128gb-sm-a175flbcafb/",
            colour="Light Blue",
            note="Galaxy A17 (SM-A175F, 4G). The 5G model (SM-A176B) looks almost identical; confirm which variant is stocked.",
        ),
        DevicePhoto(
            key="tecno-spark-50",
            brand="Tecno",
            model_names=("spark 50",),
            alt="TECNO SPARK 50 in Ink Black, back view, standing upright",
            width=255, height=800, small_width=153,
            source_url="https://d13pvy8xd75yde.cloudfront.net/global/spark50_kn4_kn4n/en/kn4-6700-0413/assets/section3-phone-black_mobile.webp",
            source_page="https://www.tecno-mobile.com/gh/phones/product-detail/product/spark-50/",
            colour="Ink Black",
            note="SPARK 50 (KN4, 4G). Not valid for SPARK 50C or SPARK 50 5G. Manufacturer image rotated 90° so the handset stands upright (camera top-left, wordmark level); no other edit.",
        ),
        DevicePhoto(
            key="itel-p80",
            brand="Itel",
            model_names=("p80", "power 80"),
            alt="itel P80 (POWER 80) in green and black, back view",
            width=650, height=410, small_width=480,
            source_url="https://www.itel-life.com/fileadmin/assets/img/plp/P80/PLP-No_Case._Still_Tough.jpg",
            source_page="https://www.itel-life.com/products/phone/p-series/power-80",
            colour="Green and Black",
            note="itel's own site routes /p-series/p80 to the POWER 80 page and files this image under plp/P80.",
        ),
    )
}


def _normalize_model(name: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9+ ]", " ", (name or "").lower()).split())


def photo_by_key(key: str):
    return DEVICE_PHOTOS.get((key or "").strip())


def photo_for_deal(deal):
    """Explicit HQ choice first; otherwise an exact brand + model-name match."""
    explicit = photo_by_key(getattr(deal, "photo_key", ""))
    if explicit:
        return explicit
    brand = canonical_brand(deal.brand.name) if getattr(deal, "brand_id", None) else ""
    model = _normalize_model(deal.model_name)
    brand_word = _normalize_model(brand.split("/")[0])
    if brand_word and model.startswith(brand_word + " "):
        model = model[len(brand_word) + 1:]
    for photo in DEVICE_PHOTOS.values():
        if photo.brand == brand and model in photo.model_names:
            return photo
    return None


def photo_choices_for(deal):
    brand = canonical_brand(deal.brand.name)
    return [photo for photo in DEVICE_PHOTOS.values() if photo.brand == brand]
