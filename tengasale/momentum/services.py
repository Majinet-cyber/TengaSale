"""Award Momentum from verified records only.

`sync(user)` compares the merchant's confirmed records with the stored events:
missing awards are added once, and awards whose record is no longer valid are
voided. It is safe to call on every page view and from a scheduled command.
Submitting an application, editing a page or tapping "paid" earns nothing.
"""

from __future__ import annotations

import logging
from datetime import timedelta

from django.core.cache import cache
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from core.business_hours import CAT_ZONE
from core.operating_mode import is_demo

from .models import MomentumAchievement, MomentumEvent, MomentumRules

logger = logging.getLogger("tengasale.momentum")

ACCURACY_WINDOW_DAYS = 90
BAD_OUTCOMES = ("cancelled", "repossession_pending", "repossessed", "ready_for_resale", "resold", "written_off")
BEHIND = ("overdue", "locked", "repossession_pending", "repossessed", "written_off")

ACHIEVEMENTS = (
    # key, title, how it is earned, icon
    ("first_activation", "First thread", "Complete your first verified activation.", "thread"),
    ("five_activations", "Five strong", "Complete five verified activations.", "five"),
    ("ten_activations", "Full cloth", "Complete ten verified activations.", "ten"),
    ("accurate", "Right first time", "9 in 10 decided applications needed no corrections (at least 10 in 90 days).", "accurate"),
    ("healthy", "Healthy portfolio", "9 in 10 of your customers are up to date (at least 5 customers).", "healthy"),
    ("consistent", "Steady hands", "Verified activations in three months running.", "steady"),
)


def _payment_contract(application):
    try:
        return application.payment_contract
    except Exception:
        return None


def _deposit_verified(contract, application) -> bool:
    """Ledger-confirmed deposit. A merchant's manual 'paid' tap is not enough."""
    if is_demo():
        return bool(contract.deposit_paid)
    pc = _payment_contract(application)
    if pc is None:
        return False
    return not pc.deposit_required or bool(pc.deposit_complete)


def _completed_contracts(user):
    from contracts.models import Contract

    return (Contract.objects.filter(application__created_by=user, status=Contract.STATUS_COMPLETE)
            .select_related("application", "application__payment_contract"))


def verified_records(user) -> tuple[dict, int]:
    """({(application_id, kind): occurred_at}, activations still waiting for a confirmed deposit)"""
    from applications.models import ApplicationCorrection

    contracts = list(_completed_contracts(user))
    corrected = set(ApplicationCorrection.objects.filter(application__created_by=user).values_list("application_id", flat=True))
    found, waiting = {}, 0
    for contract in contracts:
        app = contract.application
        if not _deposit_verified(contract, app):
            waiting += 1
            continue
        pc = _payment_contract(app)
        if pc is not None and pc.status in BAD_OUTCOMES:
            continue
        when = contract.completed_at or contract.updated_at
        found[(app.pk, MomentumEvent.KIND_ACTIVATION)] = when
        if app.pk not in corrected:
            found[(app.pk, MomentumEvent.KIND_CLEAN)] = when
        if pc is not None and pc.status == "completed":
            found[(app.pk, MomentumEvent.KIND_COMPLETED)] = pc.updated_at
    return found, waiting


@transaction.atomic
def sync(user, rules=None) -> int:
    """Bring events into line with verified records. Returns activations awaiting confirmation."""
    rules = rules or MomentumRules.current()
    found, waiting = verified_records(user)
    if not rules.is_enabled:
        return waiting
    value = {
        MomentumEvent.KIND_ACTIVATION: rules.activation_points,
        MomentumEvent.KIND_CLEAN: rules.clean_application_points,
        MomentumEvent.KIND_COMPLETED: rules.completed_contract_points,
    }
    stored = {(e.application_id, e.kind): e for e in MomentumEvent.objects.filter(user=user)}
    MomentumEvent.objects.bulk_create(
        [MomentumEvent(user=user, application_id=app_id, kind=kind, points=value[kind], occurred_at=when)
         for (app_id, kind), when in found.items() if (app_id, kind) not in stored],
        ignore_conflicts=True,  # the unique constraint settles concurrent requests
    )
    stale = [e.pk for key, e in stored.items() if key not in found and e.voided_at is None]
    revived = [e.pk for key, e in stored.items() if key in found and e.voided_at is not None]
    if stale:
        MomentumEvent.objects.filter(pk__in=stale).update(voided_at=timezone.now())
    if revived:
        MomentumEvent.objects.filter(pk__in=revived).update(voided_at=None)
    _award_achievements(user)
    return waiting


def accuracy(user) -> dict:
    from applications.models import ApplicationCorrection, FinancingApplication

    since = timezone.now() - timedelta(days=ACCURACY_WINDOW_DAYS)
    ids = list(FinancingApplication.objects.filter(created_by=user, reviewed_at__gte=since).values_list("pk", flat=True))
    corrected = ApplicationCorrection.objects.filter(application_id__in=ids).values("application_id").distinct().count()
    total = len(ids)
    return {"total": total, "clean": total - corrected, "percent": round(100 * (total - corrected) / total) if total else None}


def portfolio_health(user) -> dict:
    from portal.models import PaymentContract

    live = PaymentContract.objects.filter(source_application__created_by=user).exclude(
        status__in=("pending_activation", "cancelled", "completed"))
    total = live.count()
    good = total - live.filter(status__in=BEHIND).count()
    return {"total": total, "good": good, "percent": round(100 * good / total) if total else None}


def _months_running(dates) -> int:
    months = sorted({d.year * 12 + d.month for d in dates})
    best = run = 1 if months else 0
    for a, b in zip(months, months[1:]):
        run = run + 1 if b == a + 1 else 1
        best = max(best, run)
    return best


def _award_achievements(user):
    dates = [d.astimezone(CAT_ZONE) for d in MomentumEvent.objects.filter(
        user=user, kind=MomentumEvent.KIND_ACTIVATION, voided_at__isnull=True).values_list("occurred_at", flat=True)]
    n, acc, health = len(dates), accuracy(user), portfolio_health(user)
    earned = {
        "first_activation": n >= 1, "five_activations": n >= 5, "ten_activations": n >= 10,
        "accurate": acc["total"] >= 10 and acc["percent"] >= 90,
        "healthy": health["total"] >= 5 and health["percent"] >= 90,
        "consistent": _months_running(dates) >= 3,
    }
    have = set(MomentumAchievement.objects.filter(user=user).values_list("key", flat=True))
    MomentumAchievement.objects.bulk_create(
        [MomentumAchievement(user=user, key=k, earned_at=timezone.now()) for k, ok in earned.items() if ok and k not in have],
        ignore_conflicts=True,
    )


def _goal(done, target):
    return {"done": done, "target": target, "percent": min(100, round(100 * done / target)) if target else 0,
            "left": max(0, target - done)}


def summary(user, *, refresh=True) -> dict:
    rules = MomentumRules.current()
    waiting = sync(user, rules) if refresh else 0
    live = MomentumEvent.objects.filter(user=user, voided_at__isnull=True)
    points = live.aggregate(t=Sum("points"))["t"] or 0
    levels = rules.levels
    index = max(i for i, row in enumerate(levels) if points >= row["points"])
    nxt = levels[index + 1] if index + 1 < len(levels) else None
    floor = levels[index]["points"]
    today = timezone.now().astimezone(CAT_ZONE).date()
    week, month = today - timedelta(days=today.weekday()), today.replace(day=1)
    prev_month = (month - timedelta(days=1)).replace(day=1)
    dates = [d.astimezone(CAT_ZONE).date() for d in
             live.filter(kind=MomentumEvent.KIND_ACTIVATION).values_list("occurred_at", flat=True)]
    have = dict(MomentumAchievement.objects.filter(user=user).values_list("key", "earned_at"))
    return {
        "enabled": rules.is_enabled, "rules": rules, "points": points, "waiting": waiting,
        "level": levels[index]["name"], "level_number": index + 1, "level_count": len(levels), "levels": levels,
        "next_level": nxt, "to_next": nxt["points"] - points if nxt else 0,
        "percent": round(100 * (points - floor) / (nxt["points"] - floor)) if nxt else 100,
        "activations": len(dates),
        "cloth_total": max(12, min(60, -(-(len(dates) + 1) // 12) * 12)),
        "week": _goal(sum(d >= week for d in dates), rules.weekly_goal),
        "month": _goal(sum(d >= month for d in dates), rules.monthly_goal),
        "last_month": sum(prev_month <= d < month for d in dates),
        "accuracy": accuracy(user), "health": portfolio_health(user),
        "achievements": [{"key": k, "title": t, "how": h, "icon": i, "earned_at": have.get(k)} for k, t, h, i in ACHIEVEMENTS],
        "achieved": len(have), "recent": live.select_related("application")[:8],
    }


def home_summary(user) -> dict:
    """Home-page summary. Records are re-checked at most every five minutes to keep Home fast."""
    key = f"momentum-checked-{user.pk}"
    try:
        result = summary(user, refresh=cache.get(key) is None)
        if cache.get(key) is None:
            cache.set(key, result["waiting"], 300)
        else:
            result["waiting"] = cache.get(key)
        return result
    except Exception:
        logger.exception("Momentum summary unavailable")
        return {"enabled": False}
