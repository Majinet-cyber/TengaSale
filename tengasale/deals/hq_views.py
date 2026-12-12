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
from .pricing import (
    preview_plans,PriceConflict, create_draft, deposit_bounds, discard_pending_draft, parse_price_form,
                      preview_quote, save_pending_draft, save_pricing)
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
        "rows": rows, "q": search, "brand": brand, "status": status, "saved": (request.GET.get("saved") or "")[:12],
        "list_query": _list_query(request.GET),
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


def _list_query(source) -> str:
    """Only the product list's own filters survive the round trip (no open redirect)."""
    from urllib.parse import parse_qs, urlencode

    if isinstance(source, str):
        source = {k: v[0] for k, v in parse_qs(source).items()}
    return urlencode({k: str(source.get(k))[:80] for k in ("q", "brand", "status") if source.get(k)})


def _back_to_list(request, deal_pk, **extra):
    query = _list_query(request.POST.get("return_query") or "")
    params = "&".join(p for p in (query, f"saved={deal_pk}") if p)
    return redirect(f"{reverse('hq_products')}?{params}")


def _plan_rows(deal, form):
    """Plan editor rows: enabled flag and discount as typed (or as stored)."""
    raw = form.raw if form is not None and form.raw.get("plans_form") else None
    stored = deal.term_discounts or {}
    rows = []
    for t in (3, 6, 12):
        if raw is not None:
            enabled = raw.get(f"term_enabled_{t}") in ("on", "true", "1")
            discount = raw.get(f"term_discount_{t}", "")
        elif stored:
            enabled = str(t) in stored
            discount = stored.get(str(t), "")
        else:
            enabled = t == int(deal.term_months or 12)
            discount = ""
        rows.append({"term": t, "enabled": enabled, "discount": "0" if t == 12 else discount,
                     "error": (form.errors.get(f"term_discount_{t}") if form else "")})
    return rows


def _editor_context(request, deal, form=None, offer=None, conflict=None):
    low, high = deposit_bounds()
    pending_stale = False
    if form is None and deal.pending_changes:
        # Reopen the editor on the saved draft, not on the live terms.
        form = parse_price_form({**deal.pending_changes, "pricing_version": deal.pricing_version}, deal)
        pending_stale = deal.pending_base_version not in (None, deal.pricing_version)
    live = quote_for_deal(deal) if deal.pending_changes else None
    if offer is None:
        offer = preview_quote(deal, form) if form is not None else quote_for_deal(deal)
    return {
        "deal": deal, "offer": offer, "form": form, "raw": form.raw if form else None,
        "errors": form.errors if form else {}, "conflict": conflict,
        "blockers": deal.publication_blockers(), "warnings": deal.pricing_warnings(),
        "plans": preview_plans(deal, form), "plan_rows": _plan_rows(deal, form),
        "photo_choices": photo_choices_for(deal), "history": deal.price_changes.select_related("changed_by")[:8],
        "deposit_min": low, "deposit_max": high,
        "frequency_choices": DeviceDeal.FREQUENCY_CHOICES, "stock_choices": DeviceDeal.STOCK_CHOICES,
        "condition_choices": DeviceDeal.CONDITION_CHOICES, "term_choices": (3, 6, 12),
        "linked_applications": deal.financingapplication_set.count(),
        "page_heading": "Edit price",
        "pending": bool(deal.pending_changes), "pending_stale": pending_stale, "live_offer": live,
        "is_live": deal.publication_status == DeviceDeal.STATUS_PUBLISHED,
        "return_query": _list_query(request.POST.get("return_query") or request.GET.get("from") or ""),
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

    if action == "discard":
        discard_pending_draft(deal.pk, user=request.user)
        messages.success(request, "Draft discarded. The live offer is unchanged.")
        return redirect(reverse("hq_product_edit", args=[deal.pk]))
    if action in ("save", "draft") and deal.publication_status == DeviceDeal.STATUS_PUBLISHED:
        try:
            save_pending_draft(deal.pk, form, user=request.user)
        except PriceConflict as exc:
            messages.error(request, "Someone saved a newer version of this offer while you were editing. "
                                    "Your values are kept below; compare with the saved offer and save again.")
            return render(request, "deals/hq_product_edit.html",
                          _editor_context(request, exc.current, form, conflict=quote_for_deal(exc.current)), status=409)
        messages.success(request, f"Draft saved. The live offer for {deal.display_name} is unchanged until you choose Save & publish.")
        return _back_to_list(request, deal.pk)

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
    if change is None:
        return redirect(reverse("hq_product_edit", args=[deal.pk]))
    return _back_to_list(request, deal.pk)


@hq_required
def hq_product_quote_fragment(request, deal_id):
    """Server-side live preview (same quote service) for the editor's JS."""
    deal = get_object_or_404(DeviceDeal.objects.select_related("brand"), pk=deal_id)
    form = parse_price_form(request.POST if request.method == "POST" else request.GET, deal)
    return render(request, "deals/partials/quote_breakdown.html", {
        "offer": preview_quote(deal, form), "errors": form.errors, "show_internal": True,
        "plans": preview_plans(deal, form),
    })

