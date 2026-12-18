"""Invitation-only staff accounts.

HQ creates an invitation (role + email); Tenga emails a single-use link that
expires after INVITE_TTL_HOURS. Only a SHA-256 of the token is stored. The
person chooses their own username and password; nobody is sent a password."""
from __future__ import annotations

import hashlib
import logging
import secrets
from datetime import timedelta

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.db import transaction
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone

logger = logging.getLogger("tenga.security")


class InvitationError(Exception):
    pass


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _ttl():
    return timedelta(hours=int(getattr(settings, "INVITE_TTL_HOURS", 72)))


def _issue_token(invitation) -> str:
    token = secrets.token_urlsafe(32)
    invitation.token_hash = _hash(token)
    invitation.expires_at = timezone.now() + _ttl()
    return token


def accept_url(request, token: str) -> str:
    return request.build_absolute_uri(reverse("invite_accept", args=[token]))


def create(*, actor, email: str, role: str, full_name: str = ""):
    from django.contrib.auth import get_user_model

    from .forms import ROLE_LABELS
    from .models import StaffInvitation
    from .permissions import can_assign_role

    email = (email or "").strip().lower()
    if role not in ROLE_LABELS:
        raise InvitationError("Choose a role.")
    if not can_assign_role(actor, role):
        raise InvitationError("Only a security administrator can invite someone to an HQ role.")
    if get_user_model().objects.filter(email__iexact=email, is_active=True).exists():
        raise InvitationError("An active Tenga account already uses this email. Edit that account instead.")
    if StaffInvitation.objects.filter(email__iexact=email, accepted_at__isnull=True, revoked_at__isnull=True,
                                      expires_at__gt=timezone.now()).exists():
        raise InvitationError("This email already has an open invitation. Resend or cancel it.")
    invitation = StaffInvitation(email=email, role=role, full_name=full_name.strip()[:150], invited_by=actor)
    token = _issue_token(invitation)
    invitation.save()
    return invitation, token


def reissue(invitation, *, actor):
    from .permissions import can_assign_role

    if invitation.status in {"accepted", "revoked"}:
        raise InvitationError("This invitation can no longer be sent.")
    if not can_assign_role(actor, invitation.role):
        raise InvitationError("Only a security administrator can resend an HQ invitation.")
    token = _issue_token(invitation)  # the old link stops working
    invitation.save(update_fields=["token_hash", "expires_at"])
    return token


def revoke(invitation, *, actor):
    if invitation.status != "pending" and invitation.status != "expired":
        raise InvitationError("This invitation is already closed.")
    invitation.revoked_at = timezone.now()
    invitation.revoked_by = actor
    invitation.save(update_fields=["revoked_at", "revoked_by"])


def send(request, invitation, token: str) -> bool:
    from .forms import ROLE_LABELS

    context = {
        "name": invitation.full_name.split(" ")[0] if invitation.full_name else "",
        "role_label": ROLE_LABELS.get(invitation.role, invitation.role),
        "link": accept_url(request, token),
        "expires_at": invitation.expires_at,
        "inviter": invitation.invited_by.get_full_name() or invitation.invited_by.get_username() if invitation.invited_by else "Tenga HQ",
    }
    message = EmailMultiAlternatives(
        subject="You're invited to Tenga",
        body=render_to_string("accounts/email/invitation.txt", context),
        from_email=settings.DEFAULT_FROM_EMAIL,
        to=[invitation.email],
    )
    message.attach_alternative(render_to_string("accounts/email/invitation.html", context), "text/html")
    try:
        message.send(fail_silently=False)
    except Exception:
        logger.warning("Invitation email could not be sent (invitation %s)", invitation.pk, exc_info=True)
        return False
    invitation.sent_count += 1
    invitation.last_sent_at = timezone.now()
    invitation.save(update_fields=["sent_count", "last_sent_at"])
    return True


def find_open(token: str):
    from .models import StaffInvitation

    invitation = StaffInvitation.objects.filter(token_hash=_hash(token or "")).select_related("invited_by").first()
    if invitation is None or invitation.status != "pending":
        return None
    return invitation


def accept(token: str, *, username: str, password: str, full_name: str = ""):
    """Create the account in one transaction; the link works once."""
    from django.contrib.auth import get_user_model

    from .forms import RECOMMERCE_ROLE_CODES
    from .models import StaffInvitation, StaffRole, UserProfile
    from .permissions import can_assign_role
    from .utils import assign_role

    User = get_user_model()
    with transaction.atomic():
        invitation = StaffInvitation.objects.select_for_update().filter(token_hash=_hash(token)).first()
        if invitation is None or invitation.status != "pending":
            raise InvitationError("This invitation link is no longer valid. Ask Tenga HQ for a new one.")
        if invitation.invited_by is None or not invitation.invited_by.is_active or not can_assign_role(invitation.invited_by, invitation.role):
            raise InvitationError("This invitation link is no longer valid. Ask Tenga HQ for a new one.")
        if User.objects.filter(username__iexact=username).exists():
            raise InvitationError("That username is taken. Choose another.")
        if User.objects.filter(email__iexact=invitation.email, is_active=True).exists():
            raise InvitationError("This invitation link is no longer valid. Ask Tenga HQ for a new one.")
        name = (full_name or invitation.full_name).strip()
        first, _, last = name.partition(" ")
        user = User.objects.create_user(username=username, email=invitation.email, password=password,
                                        first_name=first[:150], last_name=last[:150])
        if invitation.role in RECOMMERCE_ROLE_CODES:
            staff_role = StaffRole.objects.filter(code=invitation.role, active=True).first()
            if not staff_role:
                raise InvitationError("This role is not set up yet. Ask Tenga HQ.")
            profile, _ = UserProfile.objects.get_or_create(user=user)
            profile.role = None
            profile.staff_role = staff_role
            profile.department = staff_role.department
            profile.user_type = UserProfile.USER_TYPE_STAFF
            profile.save(update_fields=["role", "staff_role", "department", "user_type"])
        else:
            assign_role(user, invitation.role)
        invitation.accepted_at = timezone.now()
        invitation.accepted_user = user
        invitation.save(update_fields=["accepted_at", "accepted_user"])
    return user, invitation
