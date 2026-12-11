"""HQ Products & Pricing workspace.

Mobile journey: search/filter -> choose model/variant -> edit price & plan ->
see the customer quote -> save / publish.
"""

from __future__ import annotations

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.http import HttpResponseNotAllowed
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse

from accounts.decorators import hq_required

from .catalog import brand_filter_options, hq_catalogue
from .device_media import photo_choices_for
from .models import DeviceBrand, DeviceDeal
from .pricing import PriceConflict, deposit_bounds, parse_price_form, preview_quote, save_pricing, create_draft
from .quote import quote_for_deal


def _status_counts():
    deals = list(DeviceDeal.objects.select_related("brand"))
    return {
        "all": len(deals),
        "published": sum(d.publication_status == DeviceDeal.STATUS_PUBLISHED for d in deals),
        "draft": sum(d.publication_status == DeviceDeal.STATUS_DRAFT for d in deals),
        "retired": sum(d.publication_status == DeviceDeal.STATUS_RETIRED for d in deals),
        "attention": sum(bool(d.publication_blockers() or d.pricing_warnings()) for d in deals),
    }


@hq_required
def hq_products(request):
    search = (request.GET.get("q") or "").strip()[:80]
    brand = (request.GET.get("brand") or "").strip()
    status = (request.GET.get("status") or "").strip()
    deals = hq_catalogue(search=search, brand=brand, status=status)
    rows = [{"deal": d, "quote": quote_for_deal(d), "blockers": d.publication_blockers(), "warnings": d.pricing_warnings()}
            for d in deals]
    return render(request, "deals/hq_products.html", {
        "rows": rows, "q": search, "brand": brand, "status": status,
        "brands": brand_filter_options(), "counts": _status_counts(),
        "all_brands": DeviceBrand.objects.filter(is_active=True).order_by("name"),
        "page_heading": "Products & Pricing",
    })


@hq_required
def hq_product_new(request):
    if request.method != "POST":
        return HttpResponseNotAllowed(["POST"])
    brand = DeviceBrand.objects.filter(pk=request.POST.get("brand_id")).first()
    model_name = (request.POST.get("model_name") or "").strip()
    if not brand or not model_name:
        messages.error(request, "Choose a brand and enter a model name to start a draft.")
        return redirect("hq_products")
    duplicate = DeviceDeal.objects.filter(
        brand=brand, model_name__iexact=model_name, specs__iexact=(request.POST.get("specs") or "").strip(),
    ).first()
    if duplicate:
        messages.info(request, "That model and variant already exists. Edit it here instead of creating a duplicate.")
        return redirect("hq_product_edit", deal_id=duplicate.pk)
    deal = create_draft(brand=brand, model_name=model_name, specs=request.POST.get("specs") or "", user=request.user)
    messages.success(request, f"Draft created for {deal.display_name}. Set its price and add a verified photo before publishing.")
    return redirect("hq_product_edit", deal_id=deal.pk)


def _editor_context(request, deal, form=None, offer=None, conflict=None):
    low, high = deposit_bounds()
    if offer is None:
        offer = preview_quote(deal, form) if form is not None else quote_for_deal(deal)
    return {
        "deal": deal, "offer": offer, "form": form, "raw": form.raw if form else None,
        "errors": form.errors if form else {}, "conflict": conflict,
        "blockers": deal.publication_blockers(), "warnings": deal.pricing_warnings(),
        "photo_choices": photo_choices_for(deal), "history": deal.price_changes.select_related("changed_by")[:8],
        "deposit_min": low, "deposit_max": high,
        "frequency_choices": DeviceDeal.FREQUENCY_CHOICES, "stock_choices": DeviceDeal.STOCK_CHOICES,
        "condition_choices": DeviceDeal.CONDITION_CHOICES, "term_choices": (3, 6, 12),
        "linked_applications": deal.financingapplication_set.count(),
        "page_heading": "Edit price",
    }


@hq_required
def hq_product_edit(request, deal_id):
    deal = get_object_or_404(DeviceDeal.objects.select_related("brand"), pk=deal_id)
    if request.method != "POST":
        return render(request, "deals/hq_product_edit.html", _editor_context(request, deal))

    form = parse_price_form(request.POST, deal)
    action = request.POST.get("action") or "save"
    if action == "preview" or not form.is_valid:
        if not form.is_valid:
            messages.error(request, "Check the highlighted fields. Nothing was saved.")
        return render(request, "deals/hq_product_edit.html", _editor_context(request, deal, form), status=200 if form.is_valid else 400)

    publish_action = {"publish": "publish", "unpublish": "unpublish", "retire": "retire"}.get(action, "keep")
    try:
        deal, change = save_pricing(deal.pk, form, user=request.user, publish_action=publish_action)
    except PriceConflict as exc:
        messages.error(request, "Someone saved a newer version of this offer while you were editing. "
                                "Your values are kept below; compare with the saved offer and save again.")
        return render(request, "deals/hq_product_edit.html",
                      _editor_context(request, exc.current, form, conflict=quote_for_deal(exc.current)), status=409)
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
        return render(request, "deals/hq_product_edit.html", _editor_context(request, deal, form), status=400)
    except ValueError as exc:
        messages.error(request, str(exc))
        return render(request, "deals/hq_product_edit.html", _editor_context(request, deal, form), status=400)

    if change is None:
        messages.info(request, "No changes to save.")
    else:
        when = "now" if deal.publication_status == DeviceDeal.STATUS_PUBLISHED else "when published"
        messages.success(request, f"Saved {deal.display_name} (version {deal.pricing_version}). New quotes use this price {when}; "
                                  "existing applications keep the quote they were given.")
    return redirect(reverse("hq_product_edit", args=[deal.pk]))


@hq_required
def hq_product_quote_fragment(request, deal_id):
    """Server-side live preview (same quote service) for the editor's JS."""
    deal = get_object_or_404(DeviceDeal.objects.select_related("brand"), pk=deal_id)
    form = parse_price_form(request.POST if request.method == "POST" else request.GET, deal)
    return render(request, "deals/partials/quote_breakdown.html", {
        "offer": preview_quote(deal, form), "errors": form.errors, "show_internal": True,
    })

