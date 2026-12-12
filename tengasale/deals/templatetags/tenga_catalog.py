"""One rendering path for manufacturer logos and handset photos.

Logos render as <img> (external SVG), so their internal ids/classes can never clash
with the page or each other, and always keep their intrinsic aspect ratio.
"""

from decimal import Decimal

from django import template
from django.utils.html import format_html

from deals.brand_utils import brand_display_name, brand_logo_ratio, get_brand_logo

register = template.Library()


@register.simple_tag
def brand_mark(name, height=20, decorative=False):
    url = get_brand_logo(name or "")
    label = brand_display_name(name or "")
    if not url:
        # Unknown brand: plain text label, never an imitation logo.
        return format_html('<span class="tg-brand-mark tg-brand-mark--text">{}</span>', label)
    w, h = brand_logo_ratio(name)
    height = int(height)
    width = max(1, round(height * w / h))
    return format_html(
        '<img class="tg-brand-mark" src="{}" alt="{}" width="{}" height="{}" loading="lazy" decoding="async">',
        url, "" if decorative else f"{label} logo", width, height,
    )


@register.inclusion_tag("deals/partials/device_photo.html")
def device_photo(deal, size="card", eager=False):
    photo = deal.photo if deal is not None else None
    sizes = {"thumb": "64px", "card": "(max-width: 600px) 44vw, 220px", "hero": "(max-width: 600px) 80vw, 420px"}.get(size, "220px")
    return {"photo": photo, "deal": deal, "size": size, "sizes": sizes, "eager": eager}


@register.filter
def mwk(value):
    try:
        amount = Decimal(str(value))
    except Exception:
        return "—"
    if amount == amount.to_integral():
        return f"MWK {amount:,.0f}"
    return f"MWK {amount:,.2f}"


FIELD_LABELS = {
    "cash_price": "Cash price", "default_cash_price": "Cash price", "min_cash_price": "Range from",
    "max_cash_price": "Range to", "procurement_cost": "Handset cost", "deposit_percent": "Deposit %",
    "loan_multiplier": "Multiplier", "term_months": "Duration", "installment_frequency": "Frequency",
    "publication_status": "Publication", "is_active": "Active", "stock_status": "Stock", "photo_key": "Photo",
    "model_name": "Model", "specs": "Variant", "condition": "Condition", "is_featured": "Featured",
}


@register.filter
def field_label(name):
    return FIELD_LABELS.get(name, str(name).replace("_", " ").capitalize())
