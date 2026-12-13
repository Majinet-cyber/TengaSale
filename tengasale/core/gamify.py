"""Honest progress and streaks for merchants and reviewers.

Every number comes from real records: completed handovers, recorded review
decisions and the commission ledger. Nothing is invented, estimated or
inflated, and nothing here changes money, commission or approval rules.
"""

from __future__ import annotations

from datetime import timedelta

from django.db.models import Sum
from django.utils import timezone

from core.business_hours import CAT_ZONE

DECIDED = ("approved", "approved_pending_device_lock", "device_locked", "active_contract", "completed",
           "contract_complete", "rejected", "sent_back", "correction_requested")


def _local_dates(datetimes):
    return {dt.astimezone(CAT_ZONE).date() for dt in datetimes if dt}


def day_streak(dates, today=None) -> int:
    """Consecutive days with activity, ending today (or yesterday, so a streak
    isn't lost before the first sale of the morning)."""
    today = today or timezone.now().astimezone(CAT_ZONE).date()
    day = today if today in dates else today - timedelta(days=1)
    n = 0
    while day in dates:
        n += 1
        day -= timedelta(days=1)
    return n


def merchant_progress(user) -> dict:
    from contracts.models import Contract

    now = timezone.now()
    since = now - timedelta(days=60)
    done = list(
        Contract.objects.filter(application__created_by=user, status=Contract.STATUS_COMPLETE,
                                completed_at__gte=since).values_list("completed_at", flat=True)
    )
    dates = _local_dates(done)
    today = now.astimezone(CAT_ZONE).date()
    week_start = today - timedelta(days=today.weekday())
    return {
        "sales_today": sum(1 for d in done if d and d.astimezone(CAT_ZONE).date() == today),
        "sales_week": sum(1 for d in done if d and d.astimezone(CAT_ZONE).date() >= week_start),
        "streak": day_streak(dates, today),
    }


def reviewer_progress(user) -> dict:
    from applications.models import FinancingApplication

    now = timezone.now()
    since = now - timedelta(days=60)
    rows = list(
        FinancingApplication.objects.filter(reviewed_by=user, reviewed_at__gte=since, status__in=DECIDED)
        .values_list("reviewed_at", "status")
    )
    today = now.astimezone(CAT_ZONE).date()
    today_rows = [s for t, s in rows if t and t.astimezone(CAT_ZONE).date() == today]
    return {
        "decisions_today": len(today_rows),
        "approved_today": sum(1 for s in today_rows if s != "rejected" and s not in ("sent_back", "correction_requested")),
        "streak": day_streak(_local_dates(t for t, _ in rows), today),
    }


def commission_for(application, user) -> dict | None:
    """The real commission recorded for this sale and person (pending or earned)."""
    from commissions.models import Commission

    qs = Commission.objects.filter(application=application, user=user).exclude(status=Commission.STATUS_CANCELLED)
    total = qs.aggregate(t=Sum("amount"))["t"]
    if not total:
        return None
    statuses = set(qs.values_list("status", flat=True))
    return {"amount": total, "pending": Commission.STATUS_PENDING in statuses}
