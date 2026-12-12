"""Canonical device brand names for display and deduplication."""

from django.conf import settings
from django.contrib.staticfiles.storage import staticfiles_storage

BRAND_ALIASES = {
    "redmi": "Redmi/Xiaomi",
    "xiaomi": "Redmi/Xiaomi",
    "redmi/xiaomi": "Redmi/Xiaomi",
    "redmi / xiaomi": "Redmi/Xiaomi",
    "redmi-xiaomi": "Redmi/Xiaomi",
    "redmi by xiaomi": "Redmi/Xiaomi",
    "xiaomi redmi": "Redmi/Xiaomi",
    "tecno": "Tecno",
    "tecno mobile": "Tecno",
    "itel": "Itel",
    "samsung": "Samsung",
    "samsung mobile": "Samsung",
    "infinix": "Infinix",
    "airtel": "Airtel",
    "airtel money": "Airtel",
}

VISIBLE_BRAND_NAMES = {"Tecno", "Itel", "Samsung", "Redmi/Xiaomi"}
PREFERRED_BRAND_ORDER = ["Tecno", "Itel", "Samsung", "Redmi/Xiaomi"]

BRAND_STATIC_LOGOS = {
    "Tecno": "img/brands/tecno.svg",
    "Itel": "img/brands/itel.svg",
    "Redmi/Xiaomi": "img/brands/redmi.svg",
    "Samsung": "img/brands/samsung.svg",
    "Airtel": "img/brands/airtel.svg",
}


def brand_logo_path(name: str) -> str:
    """Return one safe canonical static path, or an empty string for unknown brands."""
    return BRAND_STATIC_LOGOS.get(canonical_brand(name), "")


def get_brand_logo(name: str) -> str:
    """Resolve a known manufacturer/provider logo through Django staticfiles."""
    return brand_logo_url(brand_logo_path(name))


# Official brand styling for display. Database names stay as they are (Tecno, Itel) so
# historical foreign keys and filters keep working.
BRAND_DISPLAY_NAMES = {"Tecno": "TECNO", "Itel": "itel", "Samsung": "Samsung", "Redmi/Xiaomi": "Redmi"}

# Intrinsic aspect ratio (width, height) of each canonical logo's viewBox, so every
# rendering reserves the right space and keeps the mark's proportions.
BRAND_LOGO_RATIOS = {
    "Tecno": (101, 20),
    "Itel": (60, 30),
    "Samsung": (130, 29),
    "Redmi/Xiaomi": (352, 165),
    "Airtel": (101, 105),
}

# Prefix match catches catalogue entries where a model was typed into the brand
# field (e.g. "Samsung A17"). Longest prefixes first.
_BRAND_PREFIXES = sorted(BRAND_ALIASES, key=len, reverse=True)


def canonical_brand(name: str) -> str:
    if not name:
        return name
    key = " ".join(name.strip().lower().split())
    if key in BRAND_ALIASES:
        return BRAND_ALIASES[key]
    for alias in _BRAND_PREFIXES:
        if key.startswith(alias + " "):
            return BRAND_ALIASES[alias]
    return name.strip()


def brand_display_name(name: str) -> str:
    canonical = canonical_brand(name)
    return BRAND_DISPLAY_NAMES.get(canonical, canonical)


def brand_logo_ratio(name: str):
    return BRAND_LOGO_RATIOS.get(canonical_brand(name), (3, 1))


def spec_label(specs: str) -> str:
    """'4+128' / '4GB RAM / 128GB storage' / '4/128GB' -> '4 GB RAM · 128 GB'."""
    import re

    text = (specs or "").strip()
    numbers = re.findall(r"\d+", text)
    compact = re.fullmatch(r"\s*(\d+)\s*(?:gb)?\s*[+/]\s*(\d+)\s*(?:gb)?\s*", text, re.I)
    if compact or (len(numbers) == 2 and re.search(r"ram", text, re.I)):
        ram, storage = (compact.groups() if compact else numbers)
        return f"{ram} GB RAM · {storage} GB"
    return text


def ordered_brand_names(raw_names):
    """Unique canonical brand names in preferred display order."""
    canonical = [
        name for name in dict.fromkeys(canonical_brand(n) for n in raw_names if n)
        if name in VISIBLE_BRAND_NAMES
    ]
    ordered = [n for n in PREFERRED_BRAND_ORDER if n in canonical]
    for name in canonical:
        if name not in ordered:
            ordered.append(name)
    return ordered


def brand_logo_url(static_path: str) -> str:
    """Resolve a static brand logo path without crashing on missing manifest entries."""
    if not static_path:
        return ""
    try:
        return staticfiles_storage.url(static_path)
    except (ValueError, OSError):
        base = settings.STATIC_URL.rstrip("/")
        return f"{base}/{static_path.lstrip('/')}"
