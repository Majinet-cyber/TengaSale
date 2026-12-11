from django.shortcuts import render
from accounts.decorators import merchant_required
from core.commercial import ALLOWED_CONTRACT_TERMS, EARLY_PAYOFF_DISCOUNTS
from .brand_utils import BRAND_STATIC_LOGOS, PREFERRED_BRAND_ORDER, brand_logo_url, canonical_brand, ordered_brand_names
from .models import DeviceDeal  # noqa: F401

# Brand accent colours used in the UI
BRAND_ACCENTS = {
    "Tecno":        {"color": "#1d4ed8", "bg": "rgba(29,78,216,0.08)"},
    "Itel":         {"color": "#dc2626", "bg": "rgba(220,38,38,0.08)"},
    "Redmi/Xiaomi": {"color": "#ea580c", "bg": "rgba(234,88,12,0.08)"},
    "Samsung":      {"color": "#1d4ed8", "bg": "rgba(29,78,216,0.08)"},
    "Infinix":      {"color": "#16a34a", "bg": "rgba(22,163,74,0.08)"},
}


@merchant_required
def all_deals(request):
    from .catalog import merchant_offer_queryset, offer_payload

    # Same published, HQ-priced catalogue that choose_device enforces server-side.
    deals = merchant_offer_queryset()

    # Normalise brand name in each deal object for display (no DB write)
    for deal in deals:
        deal._canonical_brand = canonical_brand(deal.brand.name)

    deal_options = [
        {
            **offer_payload(deal),
            "min_cash_price": str(deal.min_cash_price if deal.has_price_range else deal.selling_price),
            "max_cash_price": str(deal.max_cash_price if deal.has_price_range else deal.selling_price),
            "default_cash_price": str(deal.selling_price),
            "deposit_percent": str(deal.deposit_percent),
            "loan_multiplier": str(deal.loan_multiplier),
            "term_months": deal.term_months,
            "is_lock_ready": deal.is_lock_ready,
            "term_discounts": {
                str(term): str(EARLY_PAYOFF_DISCOUNTS.get(term, 0))
                for term in ALLOWED_CONTRACT_TERMS
            },
        }
        for deal in deals
    ]

    deal_brand_names = [deal._canonical_brand for deal in deals]
    brand_names = ordered_brand_names(deal_brand_names)

    # Build brand info dict: {canonical_name: {logo_url, deal_count, accent}}
    # Seed with static SVG fallbacks so brand cards always show a logo.
    brand_info = {}
    for name in brand_names:
        static_path = BRAND_STATIC_LOGOS.get(name, "")
        brand_info[name] = {
            "logo_url": brand_logo_url(static_path) if static_path else "",
            "deal_count": 0,
            **BRAND_ACCENTS.get(name, {"color": "#ff5a00", "bg": "rgba(255,90,0,0.08)"}),
        }

    # One canonical, verified logo per brand (deals.brand_utils). Uploaded
    # DeviceBrand.logo files are no longer used, so pages cannot disagree.

    # Count deals per canonical brand
    for deal in deals:
        cn = deal._canonical_brand
        if cn in brand_info:
            brand_info[cn]["deal_count"] += 1

    return render(
        request,
        "deals/all_deals.html",
        {
            "deals": deals,
            "deal_options": deal_options,
            "brand_names": brand_names,
            "brand_info": brand_info,
            "term_options": [
                {
                    "months": term,
                    "discount_percent": EARLY_PAYOFF_DISCOUNTS.get(term, 0),
                }
                for term in ALLOWED_CONTRACT_TERMS
            ],
        },
    )
