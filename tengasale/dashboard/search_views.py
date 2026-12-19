"""HQ search: one box for contracts, applications, devices, merchants and staff.

Only sections the person's roles open are searched. Phone numbers are masked,
results are capped per section, and every link goes to a page that checks
access again on its own.
"""
from __future__ import annotations

from django.contrib.auth import get_user_model
from django.db.models import Q
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from accounts import roles
from accounts import services as s
from accounts.decorators import hq_required

LIMIT = 8
ROLE_NAMES = {"hq": "HQ", "merchant": "Merchant", "underwriter": "Underwriter", "merchant_admin": "Merchant admin",
              "tech_support": "Technical support", "support": "Customer support"}
MIN_LENGTH = 2


def mask_phone(value) -> str:
    digits = "".join(ch for ch in str(value or "") if ch.isdigit())
    return f"•••• {digits[-3:]}" if len(digits) >= 3 else ""


def _sections(user, request) -> set:
    if s.is_ceo_or_super_admin(user) or not roles.has_job_roles(user):
        return {"applications", "contracts", "devices", "people"}
    mods = roles.effective_modules(user, request)
    allowed = set()
    if mods & {s.MODULE_UNDERWRITING, s.MODULE_APPLICATIONS}:
        allowed.add("applications")
    if mods & {s.MODULE_CONTRACTS, s.MODULE_PORTFOLIO, s.MODULE_COLLECTIONS}:
        allowed.add("contracts")
    if mods & {s.MODULE_DEVICES}:
        allowed.add("devices")
    if mods & {s.MODULE_STAFF_ROLES, s.MODULE_MERCHANTS}:
        allowed.add("people")
    return allowed


def search(user, query: str, request=None) -> dict:
    from applications.models import FinancingApplication
    from contracts.models import Contract
    from device_lock.models import DeviceLockProfile

    query = (query or "").strip()[:80]
    results = {}
    if len(query) < MIN_LENGTH:
        return results
    allowed = _sections(user, request)
    digits = "".join(ch for ch in query if ch.isdigit())
    phone_q = Q(customer_phone__endswith=digits[-9:]) if len(digits) >= 6 else Q(pk__in=[])

    if "contracts" in allowed:
        rows = Contract.objects.filter(
            Q(contract_number__icontains=query) | Q(customer_name__icontains=query) | Q(imei_number__icontains=query)
            | phone_q).select_related("merchant").order_by("-id")[:LIMIT]
        results["contracts"] = [{
            "title": c.customer_name or "Customer", "ref": c.contract_number,
            "meta": " · ".join(x for x in [c.deal_name, mask_phone(c.customer_phone)] if x),
            "url": reverse("contract_detail", args=[c.pk])} for c in rows]
    if "applications" in allowed:
        rows = FinancingApplication.objects.filter(
            Q(application_number__icontains=query) | Q(customer_name__icontains=query)
            | Q(imei_number__icontains=query) | phone_q).order_by("-id")[:LIMIT]
        results["applications"] = [{
            "title": a.customer_name or "Customer", "ref": a.application_number,
            "meta": " · ".join(x for x in [a.get_status_display(), mask_phone(a.customer_phone)] if x),
            "url": f"{reverse('hq_applications')}?search={a.application_number or a.customer_name}"} for a in rows]
    if "devices" in allowed:
        rows = DeviceLockProfile.objects.filter(
            Q(imei__icontains=query) | Q(customer_name__icontains=query) | Q(serial_number__icontains=query)
            | Q(deal_name__icontains=query)).order_by("-id")[:LIMIT]
        results["devices"] = [{
            "title": d.deal_name or "Device", "ref": f"IMEI ••••{(d.imei or '')[-4:]}" if d.imei else "",
            "meta": " · ".join(x for x in [d.customer_name, d.get_lock_status_display()] if x),
            "url": (reverse("device_lock:profile_detail", args=[d.pk]))} for d in rows]
    if "people" in allowed:
        rows = get_user_model().objects.filter(
            Q(username__icontains=query) | Q(first_name__icontains=query) | Q(last_name__icontains=query)
            | Q(email__icontains=query)).select_related("profile").order_by("username")[:LIMIT]
        results["people"] = [{
            "title": u.get_full_name() or u.username, "ref": u.username,
            "meta": " · ".join(x for x in [ROLE_NAMES.get(getattr(getattr(u, "profile", None), "role", "") or "", ""),
                                           "" if u.is_active else "Suspended"] if x),
            "url": reverse("hq_user_edit", args=[u.pk])} for u in rows]
    return results


LABELS = {"contracts": "Contracts", "applications": "Applications", "devices": "Devices", "people": "People"}


@never_cache
@hq_required
@require_GET
def hq_search(request):
    query = request.GET.get("q", "")
    results = search(request.user, query, request)
    groups = [(LABELS[k], v) for k, v in results.items() if v]
    return render(request, "dashboard/hq_search.html", {
        "hq_section": "search", "query": query.strip(), "groups": groups,
        "too_short": 0 < len(query.strip()) < MIN_LENGTH, "limit": LIMIT,
    })
