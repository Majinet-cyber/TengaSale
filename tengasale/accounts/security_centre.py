"""HQ security centre: who can sign in, how, and what happened.

Viewing needs HQ. Every change needs a recent password (+ code) check, and
changes to HQ or superuser accounts need a security administrator. Secrets,
codes and tokens are never shown; an invitation link is shown once, only
when its email could not be sent."""
from __future__ import annotations

from datetime import timedelta

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.db.models import Count
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache

from . import invitations, mfa
from .decorators import hq_required
from .forms import ROLE_CHOICES, ROLE_LABELS, user_role_code
from .mfa_views import recent_auth_required
from .models import LoginEvent, MFADevice, StaffInvitation
from .permissions import PRIVILEGED_ROLES, can_assign_role, can_manage_user, is_security_admin

SECURITY_ACTIONS = (
    "staff_invited", "staff_invitation_resent", "staff_invitation_cancelled", "staff_invitation_accepted",
    "user_suspended", "user_reactivated", "sessions_revoked", "sessions_revoked_self", "mfa_reset", "mfa_enabled",
    "mfa_disabled", "mfa_recovery_codes_regenerated", "hq_user_create", "hq_user_role_change",
)


def _audit(request, action, target=None, **detail):
    from core.models import AuditLog

    from .login_security import client_ip

    AuditLog.objects.create(
        user=request.user, action=action,
        object_type=type(target).__name__ if target is not None else "",
        object_id=str(getattr(target, "pk", "") or ""),
        reason=detail.pop("reason", ""), detail=detail,
        ip_address=client_ip(request),
    )


def _people():
    User = get_user_model()
    mfa_ids = set(MFADevice.objects.filter(confirmed_at__isnull=False).values_list("user_id", flat=True))
    rows = []
    for user in User.objects.select_related("profile", "profile__staff_role").order_by("-is_active", "username"):
        code = user_role_code(user)
        if not code and not user.is_superuser:
            continue
        rows.append({
            "user": user, "role": code, "role_label": ROLE_LABELS.get(code, "Superuser" if user.is_superuser else "No role"),
            "mfa": user.pk in mfa_ids, "mfa_required": mfa.required_for(user),
            "privileged": user.is_superuser or code in PRIVILEGED_ROLES,
        })
    return rows


def _alerts(since):
    failed = LoginEvent.objects.filter(created_at__gte=since, result__in=[LoginEvent.RESULT_FAILED, LoginEvent.RESULT_THROTTLED])
    by_name = failed.exclude(username_attempted="").values("username_attempted").annotate(n=Count("id")).filter(n__gte=5).order_by("-n")[:10]
    by_ip = failed.exclude(ip_address=None).values("ip_address").annotate(n=Count("id")).filter(n__gte=10).order_by("-n")[:10]
    return list(by_name), list(by_ip)


@never_cache
@hq_required
@recent_auth_required
def hq_security(request):
    from core.models import AuditLog

    fresh_link = None
    if request.method == "POST":
        result = _handle_action(request)
        if isinstance(result, str):
            fresh_link = result
        elif result is not None:
            return result

    tab = request.GET.get("tab", "people")
    since = timezone.now() - timedelta(hours=24)
    people = _people()
    events = LoginEvent.objects.select_related("user")
    if request.GET.get("events") == "failed":
        events = events.filter(result__in=[LoginEvent.RESULT_FAILED, LoginEvent.RESULT_THROTTLED])
    by_name, by_ip = _alerts(since)
    staff = [p for p in people if p["user"].is_active]
    context = {
        "tab": tab,
        "people": people,
        "invitations": StaffInvitation.objects.select_related("invited_by", "accepted_user")[:60],
        "events": events[:150],
        "events_filter": request.GET.get("events", ""),
        "alerts_by_name": by_name,
        "alerts_by_ip": by_ip,
        "audit": AuditLog.objects.select_related("user").filter(action__in=SECURITY_ACTIONS)[:80],
        "summary": {
            "active": len(staff),
            "with_mfa": sum(1 for p in staff if p["mfa"]),
            "required_missing": sum(1 for p in staff if p["mfa_required"] and not p["mfa"]),
            "failed_24h": LoginEvent.objects.filter(created_at__gte=since, result=LoginEvent.RESULT_FAILED).count(),
            "pending_invites": sum(1 for i in StaffInvitation.objects.filter(accepted_at=None, revoked_at=None) if i.status == "pending"),
        },
        "role_choices": [(c, l) for c, l in ROLE_CHOICES if can_assign_role(request.user, c)],
        "is_security_admin": is_security_admin(request.user),
        "fresh_link": fresh_link,
    }
    return render(request, "dashboard/hq_security.html", context)


def _handle_action(request):
    """Returns a redirect, an invitation link to show once, or None."""
    action = request.POST.get("action", "")
    here = redirect(f"{request.path}?tab={request.POST.get('tab', 'people')}")

    if action == "invite":
        try:
            invitation, token = invitations.create(
                actor=request.user, email=request.POST.get("email", ""), role=request.POST.get("role", ""),
                full_name=request.POST.get("full_name", ""),
            )
        except invitations.InvitationError as exc:
            messages.error(request, str(exc))
            return here
        _audit(request, "staff_invited", invitation, role=invitation.role)
        if invitations.send(request, invitation, token):
            messages.success(request, f"Invitation sent to {invitation.email}. The link works once and expires in {int(invitations._ttl().total_seconds() // 3600)} hours.")
            return redirect(f"{request.path}?tab=invitations")
        messages.warning(request, "The email could not be sent. Copy the link below and send it to them directly. It is shown only now.")
        return invitations.accept_url(request, token)

    if action in {"resend", "cancel_invite"}:
        invitation = get_object_or_404(StaffInvitation, pk=request.POST.get("invitation_id"))
        try:
            if action == "resend":
                token = invitations.reissue(invitation, actor=request.user)
                _audit(request, "staff_invitation_resent", invitation)
                if invitations.send(request, invitation, token):
                    messages.success(request, f"New link sent to {invitation.email}. Earlier links no longer work.")
                    return redirect(f"{request.path}?tab=invitations")
                messages.warning(request, "The email could not be sent. Copy the link below. It is shown only now.")
                return invitations.accept_url(request, token)
            if not can_assign_role(request.user, invitation.role):
                raise invitations.InvitationError("Only a security administrator can cancel an HQ invitation.")
            invitations.revoke(invitation, actor=request.user)
            _audit(request, "staff_invitation_cancelled", invitation)
            messages.success(request, "Invitation cancelled. The link no longer works.")
        except invitations.InvitationError as exc:
            messages.error(request, str(exc))
        return redirect(f"{request.path}?tab=invitations")

    if action in {"suspend", "reactivate", "sign_out", "reset_mfa"}:
        target = get_object_or_404(get_user_model(), pk=request.POST.get("user_id"))
        if target.pk == request.user.pk and action in {"suspend", "reset_mfa"}:
            messages.error(request, "You cannot do that to your own account here.")
            return here
        if not can_manage_user(request.user, target):
            messages.error(request, "Only a security administrator can change HQ or superuser accounts.")
            return here
        reason = (request.POST.get("reason") or "").strip()
        if action in {"suspend", "reset_mfa"} and len(reason) < 5:
            messages.error(request, "Give a short reason. It is kept in the audit log.")
            return here
        name = target.get_full_name() or target.get_username()
        if action == "suspend":
            target.is_active = False
            target.save(update_fields=["is_active"])
            count = mfa.revoke_sessions(target)
            _audit(request, "user_suspended", target, reason=reason, sessions_ended=count)
            messages.success(request, f"{name} is suspended and signed out everywhere.")
        elif action == "reactivate":
            target.is_active = True
            target.save(update_fields=["is_active"])
            _audit(request, "user_reactivated", target)
            messages.success(request, f"{name} can sign in again.")
        elif action == "sign_out":
            count = mfa.revoke_sessions(target)
            _audit(request, "sessions_revoked", target, sessions_ended=count)
            messages.success(request, f"{name} was signed out of {count} session{'s' if count != 1 else ''}.")
        elif action == "reset_mfa":
            if not is_security_admin(request.user):
                messages.error(request, "Only a security administrator can reset two-step sign-in.")
                return here
            mfa.reset_mfa(target)
            count = mfa.revoke_sessions(target)
            _audit(request, "mfa_reset", target, reason=reason, sessions_ended=count)
            messages.success(request, f"{name}'s authenticator was removed and they were signed out. They will set up a new one at next sign-in.")
        return here

    messages.error(request, "Unknown action.")
    return here
