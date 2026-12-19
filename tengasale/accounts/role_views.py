"""HQ roles: the catalogue, who holds what, granting, revoking and switching roles.

Viewing needs HQ access to staff management. Granting or revoking needs a
security administrator (an active superuser) and a recent password check,
never for one's own account, and always with a written reason. Every change
is written to the audit log.
"""
from __future__ import annotations

from datetime import datetime, time
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from . import roles
from .decorators import hq_required
from .mfa_views import recent_auth_required
from .models import RoleAssignment, StaffRole
from .permissions import is_security_admin
from .services import MODULE_LABELS


def _audit(request, action, target, **detail):
    from core.models import AuditLog

    from .login_security import client_ip

    AuditLog.objects.create(
        user=request.user, action=action, object_type="RoleAssignment", object_id=str(target.pk),
        reason=detail.pop("reason", ""), detail=detail, ip_address=client_ip(request))


def _limit(raw):
    raw = (raw or "").replace(",", "").strip()
    if not raw:
        return None
    try:
        value = Decimal(raw)
    except InvalidOperation:
        raise ValueError("Approval limit must be a number of kwacha.")
    if value < 0:
        raise ValueError("Approval limit cannot be negative.")
    return value


def _end(raw):
    if not raw:
        return None
    try:
        day = datetime.strptime(raw, "%Y-%m-%d").date()
    except ValueError:
        raise ValueError("End date must be a date.")
    if day < timezone.localdate():
        raise ValueError("End date cannot be in the past.")
    return timezone.make_aware(datetime.combine(day, time.max), timezone.get_current_timezone())


@never_cache
@hq_required
@recent_auth_required
def hq_role_assignments(request):
    User = get_user_model()
    if request.method == "POST":
        return _change(request)
    catalogue = StaffRole.objects.filter(active=True).select_related("department").order_by("name")
    now = timezone.now()
    current = RoleAssignment.objects.filter(revoked_at__isnull=True).select_related(
        "user", "staff_role", "merchant", "granted_by").order_by("user__username")
    holders = {}
    for a in current:
        if a.is_active(now):
            holders.setdefault(a.staff_role_id, []).append(a)
    rows = [{
        "role": role,
        "modules": [MODULE_LABELS.get(m, m) for m in (role.module_permissions or [])],
        "holders": holders.get(role.pk, []),
        "landing": roles.WORKSPACES.get(role.workspace, ""),
    } for role in catalogue]
    return render(request, "accounts/hq_roles.html", {
        "hq_section": "people",
        "rows": rows,
        "assignments": [a for a in current if a.is_active(now)],
        "scheduled": [a for a in current if a.starts_at > now],
        "recent_revoked": RoleAssignment.objects.filter(revoked_at__isnull=False).select_related(
            "user", "staff_role", "revoked_by").order_by("-revoked_at")[:20],
        "people": User.objects.filter(is_active=True).order_by("username"),
        "merchants": User.objects.filter(is_active=True, profile__role="merchant").order_by("username"),
        "catalogue": catalogue,
        "can_change": is_security_admin(request.user),
    })


def _change(request):
    if not is_security_admin(request.user):
        messages.error(request, "Only a security administrator can grant or revoke roles.")
        return redirect("hq_role_assignments")
    action = request.POST.get("action")
    reason = (request.POST.get("reason") or "").strip()
    if not reason:
        messages.error(request, "Write a reason for this change.")
        return redirect("hq_role_assignments")
    if action == "grant":
        return _grant(request, reason)
    if action == "revoke":
        a = get_object_or_404(RoleAssignment, pk=request.POST.get("assignment"), revoked_at__isnull=True)
        if a.user_id == request.user.pk:
            messages.error(request, "You cannot change your own roles. Ask another security administrator.")
            return redirect("hq_role_assignments")
        a.revoked_at, a.revoked_by = timezone.now(), request.user
        a.save(update_fields=["revoked_at", "revoked_by"])
        _audit(request, "role_revoked", a, reason=reason, role=a.staff_role.name, user=a.user.get_username())
        messages.success(request, f"{a.user.get_username()} no longer holds {a.staff_role.name}.")
    return redirect("hq_role_assignments")


def _grant(request, reason):
    from .utils import assign_role, get_user_portal_role, ROLE_GROUPS

    User = get_user_model()
    person = get_object_or_404(User, pk=request.POST.get("user"), is_active=True)
    role = get_object_or_404(StaffRole, pk=request.POST.get("staff_role"), active=True)
    if person.pk == request.user.pk:
        messages.error(request, "You cannot change your own roles. Ask another security administrator.")
        return redirect("hq_role_assignments")
    try:
        limit = _limit(request.POST.get("approval_limit"))
        ends_at = _end(request.POST.get("ends_at"))
    except ValueError as error:
        messages.error(request, str(error))
        return redirect("hq_role_assignments")
    merchant = None
    if request.POST.get("merchant"):
        merchant = get_object_or_404(User, pk=request.POST.get("merchant"), profile__role="merchant")
    a = RoleAssignment.objects.create(
        user=person, staff_role=role, region=(request.POST.get("region") or "").strip()[:30],
        district=(request.POST.get("district") or "").strip()[:80], merchant=merchant, approval_limit=limit,
        ends_at=ends_at, granted_by=request.user, reason=reason[:255])
    portal_note = ""
    if not get_user_portal_role(person) and role.portal_role in ROLE_GROUPS:
        assign_role(person, role.portal_role)
        portal_note = f" Their workspace is now {role.portal_role}."
    elif get_user_portal_role(person) != role.portal_role and role.portal_role in ROLE_GROUPS:
        portal_note = (f" Note: their account opens the {get_user_portal_role(person)} workspace, "
                       f"not {role.portal_role}. Change it in People if this is their main job.")
    _audit(request, "role_granted", a, reason=reason, role=role.name, user=person.get_username(),
           scope=a.scope_label, approval_limit=str(limit) if limit is not None else "",
           ends_at=ends_at.isoformat() if ends_at else "")
    messages.success(request, f"{person.get_username()} now holds {role.name} ({a.scope_label}).{portal_note}")
    return redirect("hq_role_assignments")


@login_required
@require_POST
def role_switch(request):
    """Work as one of your roles for this session, or as all of them."""
    wanted = request.POST.get("assignment")
    if not wanted:
        request.session.pop("active_role_assignment", None)
        messages.success(request, "You are working with all of your roles.")
    else:
        a = next((x for x in roles.active_assignments(request.user) if str(x.pk) == wanted), None)
        if a is None:
            messages.error(request, "That role is not yours or has ended.")
        else:
            request.session["active_role_assignment"] = a.pk
            messages.success(request, f"You are working as {a.staff_role.name}.")
    from .utils import role_redirect_url

    return redirect(role_redirect_url(request.user))
