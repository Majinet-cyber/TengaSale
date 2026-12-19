"""Tenga Beam pages. HQ only, read-only: no page here changes anything."""
from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from accounts.decorators import hq_required

from . import beam

SCREENS = [
    ("overview", "Executive overview"),
    ("cash", "Collections and cash"),
    ("contracts", "Contracts and underwriting"),
    ("risk", "Portfolio and risk"),
    ("operations", "Operations and health"),
]


@hq_required
@require_GET
@never_cache
def beam_page(request):
    tv = request.GET.get("mode") == "tv"
    return render(request, "dashboard/beam.html", {
        "tv": tv,
        "screens": SCREENS,
        "definitions": beam.METRIC_DEFINITIONS,
        "not_available": [(key.replace("_", " ").capitalize(), reason) for key, reason in beam.NOT_AVAILABLE.items()],
    })


@hq_required
@require_GET
@never_cache
def beam_data(request):
    return JsonResponse(beam.snapshot())
