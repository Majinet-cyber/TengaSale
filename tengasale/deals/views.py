from django.http import JsonResponse
from django.shortcuts import render

from accounts.decorators import merchant_required

from .brand_utils import BRAND_STATIC_LOGOS, brand_logo_url, canonical_brand, ordered_brand_names
from .models import DeviceDeal  # noqa: F401


def _plans(deal, cash_price=None) -> list[dict]:
    """Every plan HQ published for this phone, priced by deals.quote."""
    from .quote import plan_options

    return [
        {
            "term": q.term_months, "cash": str(q.cash_price), "deposit": str(q.deposit), "total": str(q.total_payable),
            "installment": str(q.installment), "final": str(q.final_installment), "count": q.installment_count,
            "per": q.frequency_label, "per_day": str(q.daily_equivalent), "saving": str(q.term_saving),
        }
        for q in plan_options(deal, cash_price=cash_price) if q.is_valid
    ]


@merchant_required
def all_deals(request):
    from .catalog import merchant_offer_queryset, offer_payload

    # Same published, HQ-priced catalogue that choose_device enforces server-side.
    deals = merchant_offer_queryset()
    deal_options = [
        {
            **offer_payload(deal),
            "min_cash_price": str(deal.min_cash_price if deal.has_price_range else deal.selling_price),
            "max_cash_price": str(deal.max_cash_price if deal.has_price_range else deal.selling_price),
            "default_cash_price": str(deal.selling_price),
            "plans": _plans(deal),
        }
        for deal in deals
    ]
    # A phone without a valid HQ plan cannot be sold, so it is not shown.
    deal_options = [option for option in deal_options if option["plans"]]
    models = {(option["brand"], option["model_name"]) for option in deal_options}
    brand_cards = [
        {"name": name, "count": sum(1 for brand, _model in models if brand == name),
         "logo_url": brand_logo_url(BRAND_STATIC_LOGOS[name]) if BRAND_STATIC_LOGOS.get(name) else ""}
        for name in ordered_brand_names([brand for brand, _model in models])
    ]
    return render(request, "deals/all_deals.html", {
        "deals": deal_options,
        "deal_options": deal_options,
        "brand_cards": brand_cards,
        "model_count": len(models),
    })


@merchant_required
def deal_plans(request, deal_id):
    """Server quote for another cash price inside the range HQ allows for this phone."""
    from .catalog import merchant_offer_queryset

    deal = merchant_offer_queryset().filter(pk=deal_id).first()
    if deal is None:
        return JsonResponse({"ok": False, "error": "This phone is no longer on offer."}, status=404)
    try:
        price = deal.allowed_cash_price(request.GET.get("price") or None)
    except (ValueError, TypeError):
        return JsonResponse({"ok": False, "error": "That price is outside the range HQ allows."}, status=400)
    return JsonResponse({"ok": True, "plans": _plans(deal, price)})
