from datetime import timedelta

from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.template.response import TemplateResponse
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from core.view_safety import safe_page

from .models import Notification as N

GROUPS = {
    "applications": ("Applications", "bi-files", {
        N.TYPE_APP_SUBMITTED, N.TYPE_APP_SENT_BACK, N.TYPE_APP_APPROVED, N.TYPE_APP_REJECTED, N.TYPE_TERMS_PENDING,
        N.TYPE_READY_ACTIVATION, N.TYPE_APP_ACTIVATED, N.TYPE_APP_COMPLETED, N.TYPE_NEW_APPLICATION, N.TYPE_ASSIGNED,
        N.TYPE_RESUBMISSION, N.TYPE_SLA_WARNING, N.TYPE_HIGH_RISK, N.TYPE_CONTRACT_UPDATE}),
    "payments": ("Payments", "bi-cash-stack", {
        N.TYPE_DEPOSIT_PAID, N.TYPE_PAYMENT_RECEIVED, N.TYPE_CUSTOMER_OVERDUE, N.TYPE_APP_DEFAULTED,
        N.TYPE_HIGH_EXPOSURE, N.TYPE_DEFAULT_RISK}),
    "devices": ("Phones", "bi-phone", {
        N.TYPE_DEVICE_LOCKED, N.TYPE_CUSTOMER_LOCKED, N.TYPE_IMEI_MISMATCH, N.TYPE_WARRANTY_FAILURE, N.TYPE_RECOVERY_UPDATE}),
    "tenga": ("Tenga", "bi-megaphone", {
        N.TYPE_SYSTEM_ERROR, N.TYPE_APP_UPDATE, N.TYPE_MAINTENANCE, N.TYPE_SUPPORT_UPDATE}),
}
ICONS = {kind: icon for _label, icon, kinds in GROUPS.values() for kind in kinds}


def _safe_path(request, candidate, fallback):
    """Only ever follow a link inside this site."""
    if candidate and url_has_allowed_host_and_scheme(candidate, allowed_hosts={request.get_host()},
                                                     require_https=request.is_secure()):
        return candidate
    return fallback


def _day_label(moment):
    day, today = timezone.localtime(moment).date(), timezone.localdate()
    if day == today:
        return "Today"
    if day == today - timedelta(days=1):
        return "Yesterday"
    return f"{day:%A}" if day > today - timedelta(days=7) else f"{day.day} {day:%B %Y}"


@login_required
@safe_page("Notifications")
def notification_list(request):
    group = request.GET.get("group", "")
    rows = N.visible_to(request.user).order_by("-created_at", "-pk")
    if group == "unread":
        rows = rows.filter(unread=True)
    elif group in GROUPS:
        rows = rows.filter(notification_type__in=GROUPS[group][2])
    else:
        group = ""
    page = Paginator(rows, 25).get_page(request.GET.get("page"))
    for row in page:
        row.icon = ICONS.get(row.notification_type, "bi-bell")
        row.day = _day_label(row.created_at)
    return TemplateResponse(request, "notifications/list.html", {
        "notifications": page.object_list,
        "page": page,
        "pager_query": f"group={group}" if group else "",
        "group": group,
        "filters": [("", "All"), ("unread", "Unread")] + [(key, value[0]) for key, value in GROUPS.items()],
        "unread_count": N.unread_count_for(request.user),
        "page_title": "Notifications",
        "page_heading": "Notifications",
    })


def _mine(request, pk):
    return get_object_or_404(N, Q(recipient=request.user) | Q(recipient__isnull=True), pk=pk)


@login_required
@require_POST
def open_notification(request, pk):
    """Mark read, then go to the record. That page applies its own permissions."""
    notif = _mine(request, pk)
    notif.mark_read_for(request.user)
    return redirect(_safe_path(request, notif.link, reverse("notifications_list")))


@login_required
@require_POST
def mark_read(request, pk):
    _mine(request, pk).mark_read_for(request.user)
    return redirect(_safe_path(request, request.POST.get("next") or request.META.get("HTTP_REFERER"), "/"))


@login_required
@require_POST
def mark_all_read(request):
    N.mark_all_read_for(request.user)
    return redirect(_safe_path(request, request.POST.get("next"), reverse("notifications_list")))


@login_required
def unread_count_api(request):
    return JsonResponse({"unread_count": N.unread_count_for(request.user)})


@login_required
def dropdown_partial(request):
    return TemplateResponse(request, "notifications/dropdown.html", {
        "notifications": N.for_user(request.user, limit=8),
        "unread_count": N.unread_count_for(request.user),
    })
