"""Shared catalogue reads: one definition of "what can be sold" for every role.

HQ sees everything (drafts, retired, missing photos). Merchants and the public see
only published, active, in-stock-or-limited offers whose brand has a verified logo
and whose model has a verified photo. Product identity, photo, logo and quote come
from the same DeviceDeal row and deals.quote for everyone.
"""

from __future__ import annotations

from django.db.models import Q

from .brand_utils import PREFERRED_BRAND_ORDER, brand_display_name, brand_logo_path, canonical_brand, get_brand_logo
from .models import DeviceDeal
from .quote import quote_for_deal


def _published_base():
    return (
        DeviceDeal.objects.filter(
            publication_status=DeviceDeal.STATUS_PUBLISHED,
            is_active=True,
            brand__is_active=True,
        )
        .exclude(stock_status=DeviceDeal.STOCK_OUT)
        .select_related("brand")
    )


def sellable(deals):
    """Published rows with a price and a verified brand logo.

    A verified photo is required to *publish* (DeviceDeal.publication_blockers). Offers
    that were already live before photos were tracked stay sellable; they render an
    explicit "photo pending" frame (never another model's picture) and appear in the
    HQ attention list until a verified photo is added."""
    # A row storing two different prices is never sold until HQ saves one price.
    return [
        deal for deal in deals
        if deal.selling_price > 0 and not deal.has_conflicting_prices and brand_logo_path(deal.brand.name)
    ]


def merchant_offer_queryset():
    """Queryset of offers a merchant may select (server-side gate for choose_device)."""
    ids = [deal.pk for deal in sellable(_published_base())]
    return DeviceDeal.objects.filter(pk__in=ids).select_related("brand").order_by("brand__name", "model_name", "specs")


def public_offers(limit=None):
    deals = sorted(
        sellable(_published_base()),
        key=lambda d: (not d.is_featured, -d.popularity_score, _brand_rank(d.brand.name), d.model_name),
    )
    return deals[:limit] if limit else deals


def _brand_rank(name):
    canonical = canonical_brand(name)
    return PREFERRED_BRAND_ORDER.index(canonical) if canonical in PREFERRED_BRAND_ORDER else 99


def offer_payload(deal, *, term_months=None) -> dict:
    """JSON-safe description used by merchant and public JavaScript."""
    offer = quote_for_deal(deal, term_months=term_months)
    photo = deal.photo
    return {
        "id": deal.pk,
        "brand": canonical_brand(deal.brand.name),
        "brand_display": brand_display_name(deal.brand.name),
        "brand_logo_url": get_brand_logo(deal.brand.name),
        "model_name": deal.model_name,
        "display_name": deal.display_name,
        "specs": deal.specs,
        "spec_label": deal.spec_label,
        "condition": deal.get_condition_display(),
        "stock_status": deal.get_stock_status_display(),
        "photo_url": photo.src if photo else "",
        "photo_srcset": photo.srcset if photo else "",
        "photo_alt": photo.alt if photo else "",
        "photo_width": photo.width if photo else 0,
        "photo_height": photo.height if photo else 0,
        "pricing_version": deal.pricing_version,
        "quote": {
            "cash_price": str(offer.cash_price),
            "contract_total": str(offer.contract_total),
            "deposit": str(offer.deposit),
            "deposit_percent": str(offer.deposit_percent),
            "amount_financed": str(offer.amount_financed),
            "frequency": offer.frequency,
            "frequency_label": offer.frequency_label,
            "term_months": offer.term_months,
            "installment_count": offer.installment_count,
            "installment": str(offer.installment),
            "final_installment": str(offer.final_installment),
            "total_payable": str(offer.total_payable),
        },
    }


def hq_catalogue(*, search="", brand="", status=""):
    deals = DeviceDeal.objects.select_related("brand").order_by("brand__name", "model_name", "specs")
    if search:
        for word in search.split():
            deals = deals.filter(Q(model_name__icontains=word) | Q(brand__name__icontains=word) | Q(specs__icontains=word))
    if brand:
        brand_ids = [b.pk for b in {d.brand for d in deals} if canonical_brand(b.name) == brand]
        deals = deals.filter(brand_id__in=brand_ids)
    if status in {DeviceDeal.STATUS_DRAFT, DeviceDeal.STATUS_PUBLISHED, DeviceDeal.STATUS_RETIRED}:
        deals = deals.filter(publication_status=status)
    elif status == "attention":
        deals = [d for d in deals if d.publication_blockers() or d.pricing_warnings()]
    return list(deals)


def brand_filter_options():
    names = {canonical_brand(d.brand.name) for d in DeviceDeal.objects.select_related("brand")}
    ordered = [n for n in PREFERRED_BRAND_ORDER if n in names] + sorted(n for n in names if n not in PREFERRED_BRAND_ORDER)
    return [
        {"value": n, "label": brand_display_name(n), "logo_url": get_brand_logo(n), "has_logo": bool(brand_logo_path(n))}
        for n in ordered
    ]
