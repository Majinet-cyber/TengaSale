"""Tenga Beam pages. HQ only. They show Upya's figures and change nothing in Upya.

The only things saved are a person's own "seen until" mark and the milestones HQ chooses.
"""
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.http import HttpResponse, HttpResponseBadRequest, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.dateparse import parse_datetime
from django.utils.timezone import is_aware
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from accounts.decorators import hq_required
from accounts.roles import is_read_only

from . import beam
from .models import Milestone

SCREENS = [("pulse", "Pulse"), ("cash", "Cash"), ("health", "Health"), ("growth", "Growth")]


def _page(request, *, investor):
    shown = beam.INVESTOR_FINANCE + beam.INVESTOR_CONTRACTS + beam.INVESTOR_RISK
    return render(request, "dashboard/beam.html", {
        "tv": request.GET.get("mode") == "tv", "investor": investor,
        "screens": [s for s in SCREENS if not (investor and s[0] == "growth")],
        "data_url": reverse("hq_beam_investor_data" if investor else "hq_beam_data"),
        "definitions": {k: v for k, v in beam.METRIC_DEFINITIONS.items() if not investor or k in shown},
        "not_available": beam.NOT_AVAILABLE,
        "can_set": not investor and not is_read_only(request.user, request),
    })


@hq_required
@require_GET
@never_cache
def beam_page(request):
    return _page(request, investor=False)


@hq_required
@require_GET
@never_cache
def beam_data(request):
    return JsonResponse({**beam.snapshot(), "away": beam.away(request.user)})


@hq_required
@require_GET
@never_cache
def beam_investor_page(request):
    return _page(request, investor=True)


@hq_required
@require_GET
@never_cache
def beam_investor_data(request):
    return JsonResponse(beam.investor_snapshot())


@hq_required
@require_POST
def beam_seen(request):
    until = parse_datetime(request.POST.get("until", "").replace(" ", "+"))
    if until is None or not is_aware(until):
        return HttpResponseBadRequest("Missing time")
    beam.acknowledge(request.user, until)
    return HttpResponse(status=204)


@hq_required
@require_http_methods(["GET", "POST"])
@never_cache
def beam_milestones(request):
    from core.models import AuditLog

    if request.method == "POST":
        if request.POST.get("action") == "switch":
            row = Milestone.objects.filter(pk=request.POST.get("id") or 0).first()
            if row:
                row.active = not row.active
                row.save(update_fields=["active"])
                AuditLog.objects.create(user=request.user, action="beam_milestone_switched", object_type="Milestone", object_id=str(row.pk),
                                        detail={"milestone": row.label, "on": row.active})
                messages.success(request, f"{row.label} is {'on' if row.active else 'off'}.")
        else:
            metric = request.POST.get("metric", "")
            try:
                threshold = Decimal(request.POST.get("threshold", "").replace(",", "").strip())
            except InvalidOperation:
                threshold = Decimal("0")
            too_big = Decimal("100") if metric == Milestone.ON_TIME else Decimal("1000000000000")
            if metric not in dict(Milestone.METRICS) or not threshold.is_finite() or not 1 <= threshold <= too_big or threshold != int(threshold):
                messages.error(request, "Choose what to measure and enter a whole number above zero.")
            else:
                row, made = Milestone.objects.get_or_create(
                    metric=metric, threshold=threshold,
                    defaults={"created_by": request.user, "min_sample": 30 if metric == Milestone.ON_TIME else 0})
                if made:
                    AuditLog.objects.create(user=request.user, action="beam_milestone_added", object_type="Milestone",
                                            object_id=str(row.pk), detail={"milestone": row.label})
                messages.success(request, f"{row.label} added." if made else f"{row.label} is already on the list.")
        return redirect("hq_beam_milestones")
    return render(request, "dashboard/beam_milestones.html", {"rows": Milestone.objects.all(), "metrics": Milestone.METRICS})
