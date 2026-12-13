"""Reviewer assignment. Two strategies, one set of rules.

* ``claim_next`` (default, used by the demo): the reviewer taps and the
  server hands over the oldest eligible waiting case.
* ``fair_offer``: the server offers the oldest eligible waiting case to the
  eligible available reviewer who has waited longest. Only that reviewer can
  start it, before a server-side expiry. Tapping refresh faster wins nothing.

Both obey the configured QueueRule (active limit, cooldown) and both
re-check eligibility inside the transaction that assigns the case, with the
reviewer's user row locked so two tabs cannot exceed the limit.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import Optional

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.db.models import Max, Q
from django.utils import timezone

from applications.models import FinancingApplication, ReviewerAvailability, ReviewOffer
from core.models import QueueRule

CLAIM_NEXT = "claim_next"
FAIR_OFFER = "fair_offer"


def strategy() -> str:
    value = str(getattr(settings, "REVIEW_ASSIGNMENT_STRATEGY", CLAIM_NEXT) or CLAIM_NEXT).lower()
    return value if value in (CLAIM_NEXT, FAIR_OFFER) else CLAIM_NEXT


def offer_seconds() -> int:
    return int(getattr(settings, "REVIEW_OFFER_SECONDS", 90))


def heartbeat_seconds() -> int:
    return int(getattr(settings, "REVIEW_HEARTBEAT_STALE_SECONDS", 60))


def rule() -> QueueRule:
    return QueueRule.for_country("MW")


def waiting_cases():
    return FinancingApplication.objects.filter(status="pending_review", claimed_by__isnull=True)


# ── Eligibility ──────────────────────────────────────────────────────────────
@dataclass
class Eligibility:
    state: str                      # "ok" | "at_capacity" | "cooldown"
    active_count: int
    limit: int
    cooldown_until: Optional[object] = None

    @property
    def ok(self):
        return self.state == "ok"


def eligibility(user, now=None) -> Eligibility:
    now = now or timezone.now()
    r = rule()
    active = FinancingApplication.objects.filter(claimed_by=user, status="under_review").count()
    if active >= r.max_active_applications:
        return Eligibility("at_capacity", active, r.max_active_applications)
    last = (
        FinancingApplication.objects.filter(claimed_by=user).exclude(claimed_at=None)
        .aggregate(m=Max("claimed_at"))["m"]
    )
    if last and r.cooldown_minutes:
        until = last + timedelta(minutes=r.cooldown_minutes)
        if until > now:
            return Eligibility("cooldown", active, r.max_active_applications, until)
    return Eligibility("ok", active, r.max_active_applications)


def _lock_user(user):
    get_user_model().objects.select_for_update().filter(pk=user.pk).first()


def _assign(app, user, now):
    app.claimed_by = user
    app.claimed_at = now
    app.status = "under_review"
    app.review_status = "under_review"
    app.save(update_fields=["claimed_by", "claimed_at", "status", "review_status"])


# ── Strategy 1: claim next ──────────────────────────────────────────────────
def claim_next(user) -> tuple[Optional[FinancingApplication], str]:
    """Return (application, reason). reason ∈ ok/at_capacity/cooldown/empty."""
    now = timezone.now()
    with transaction.atomic():
        _lock_user(user)
        elig = eligibility(user, now)
        if not elig.ok:
            return None, elig.state
        # Cases currently offered to someone else are not up for grabs.
        offered_ids = ReviewOffer.objects.filter(status=ReviewOffer.STATUS_OFFERED).values("application_id")
        app = (
            waiting_cases().exclude(pk__in=offered_ids)
            .select_for_update(skip_locked=True)
            .order_by("submitted_at", "id")
            .first()
        )
        if not app:
            return None, "empty"
        _assign(app, user, now)
        return app, "ok"


# ── Strategy 2: fair offers ─────────────────────────────────────────────────
def set_available(user, available: bool):
    now = timezone.now()
    with transaction.atomic():
        row, _ = ReviewerAvailability.objects.select_for_update().get_or_create(user=user)
        row.available = bool(available)
        row.last_heartbeat_at = now
        row.save()
        if not available:
            # Pausing withdraws an unstarted offer; it is requeued at once.
            ReviewOffer.objects.filter(reviewer=user, status=ReviewOffer.STATUS_OFFERED).update(
                status=ReviewOffer.STATUS_WITHDRAWN, resolved_at=now,
            )


def heartbeat(user):
    ReviewerAvailability.objects.filter(user=user).update(last_heartbeat_at=timezone.now())


def expire_offers(now=None) -> int:
    now = now or timezone.now()
    return ReviewOffer.objects.filter(status=ReviewOffer.STATUS_OFFERED, expires_at__lte=now).update(
        status=ReviewOffer.STATUS_EXPIRED, resolved_at=now,
    )


def _eligible_reviewers(now):
    """Available, recently seen, no open offer — longest idle first."""
    fresh = now - timedelta(seconds=heartbeat_seconds())
    rows = (
        ReviewerAvailability.objects.filter(available=True, last_heartbeat_at__gte=fresh)
        .exclude(user__review_offers__status=ReviewOffer.STATUS_OFFERED)
        .select_related("user")
    )
    candidates = []
    for row in rows:
        user = row.user
        if not user.is_active or not eligibility(user, now).ok:
            continue
        last_claim = (
            FinancingApplication.objects.filter(claimed_by=user).aggregate(m=Max("claimed_at"))["m"]
        )
        last_offer = ReviewOffer.objects.filter(reviewer=user).aggregate(m=Max("offered_at"))["m"]
        idle_since = max([t for t in (last_claim, last_offer, row.changed_at) if t] or [now])
        candidates.append((idle_since, user.pk, user))
    candidates.sort(key=lambda c: (c[0], c[1]))
    return [c[2] for c in candidates]


def dispatch(now=None) -> int:
    """Expire stale offers and make new ones. Safe to call from any request."""
    now = now or timezone.now()
    made = 0
    with transaction.atomic():
        expire_offers(now)
        reviewers = _eligible_reviewers(now)
        if not reviewers:
            return 0
        open_app_ids = ReviewOffer.objects.filter(status=ReviewOffer.STATUS_OFFERED).values("application_id")
        apps = list(
            waiting_cases().exclude(pk__in=open_app_ids)
            .select_for_update(skip_locked=True)
            .order_by("submitted_at", "id")[: len(reviewers)]
        )
        for app, reviewer in zip(apps, reviewers):
            try:
                with transaction.atomic():
                    ReviewOffer.objects.create(
                        application=app, reviewer=reviewer,
                        expires_at=now + timedelta(seconds=offer_seconds()),
                    )
                    made += 1
            except IntegrityError:
                continue  # another dispatcher got there first
    return made


def current_offer(user) -> Optional[ReviewOffer]:
    return (
        ReviewOffer.objects.filter(reviewer=user, status=ReviewOffer.STATUS_OFFERED, expires_at__gt=timezone.now())
        .select_related("application").first()
    )


def start_offer(user, offer_id) -> tuple[Optional[FinancingApplication], str]:
    now = timezone.now()
    with transaction.atomic():
        _lock_user(user)
        offer = ReviewOffer.objects.select_for_update().filter(pk=offer_id, reviewer=user).first()
        if not offer:
            return None, "not_yours"
        if offer.status != ReviewOffer.STATUS_OFFERED:
            # A second tap on an offer already started returns the same case.
            if offer.status == ReviewOffer.STATUS_STARTED:
                return offer.application, "ok"
            return None, "expired"
        if offer.expires_at <= now:
            offer.status = ReviewOffer.STATUS_EXPIRED
            offer.resolved_at = now
            offer.save(update_fields=["status", "resolved_at"])
            return None, "expired"
        elig = eligibility(user, now)
        if elig.state == "at_capacity":
            return None, "at_capacity"
        app = FinancingApplication.objects.select_for_update().get(pk=offer.application_id)
        if app.status != "pending_review" or app.claimed_by_id:
            offer.status = ReviewOffer.STATUS_WITHDRAWN
            offer.resolved_at = now
            offer.save(update_fields=["status", "resolved_at"])
            return None, "gone"
        _assign(app, user, now)
        offer.status = ReviewOffer.STATUS_STARTED
        offer.resolved_at = now
        offer.save(update_fields=["status", "resolved_at"])
        return app, "ok"


def queue_state(user) -> dict:
    """One real state for the home card, with server timestamps."""
    now = timezone.now()
    elig = eligibility(user, now)
    data = {
        "strategy": strategy(),
        "server_now": now.isoformat(),
        "active_count": elig.active_count,
        "limit": elig.limit,
        "waiting_count": waiting_cases().count(),
    }
    if elig.state == "at_capacity":
        data["state"] = "at_capacity"
        return data
    if strategy() == FAIR_OFFER:
        dispatch(now)
        offer = current_offer(user)
        avail = ReviewerAvailability.objects.filter(user=user).first()
        fresh = now - timedelta(seconds=heartbeat_seconds())
        data["online_count"] = ReviewerAvailability.objects.filter(available=True, last_heartbeat_at__gte=fresh).count()
        data["available"] = bool(avail and avail.available)
        if offer:
            data.update(state="offered", offer_id=offer.pk, offer_expires_at=offer.expires_at.isoformat())
            return data
        if not data["available"]:
            data["state"] = "paused"
            return data
    if elig.state == "cooldown":
        data.update(state="cooldown", next_available_at=elig.cooldown_until.isoformat())
        return data
    data["state"] = "waiting" if strategy() == FAIR_OFFER or not data["waiting_count"] else "can_claim"
    return data
