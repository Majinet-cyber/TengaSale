"""The one place that decides which Upya records count, and what each total means.

HQ, the portfolio, exports and Beam all read from here, so the same question
always has the same answer. A contract counts only after HQ marked it real:
test contracts, unreviewed contracts and records Upya no longer returns are
left out on the server, never just hidden on a page.
"""
from __future__ import annotations

from datetime import datetime, time, timedelta
from decimal import Decimal

from django.db.models import Count, Q, Sum
from django.utils import timezone

from .models import PortfolioSnapshot, UpyaContract, UpyaPayment

METRICS_VERSION = 1
OPEN = ("ENABLED", "LOCKED")
NOT_SIGNED = ("Pending", "Approved", "Rejected", "Cancelled")  # Upya still reports these as LOCKED
ZERO = Decimal("0")

DEFINITIONS = {
    "outstanding": "What customers still owe on open contracts: Upya remainingDebt, ENABLED and LOCKED. Not a market value.",
    "originated": "Full contract price of every real, signed contract that is not cancelled: Upya totalCost.",
    "open_contracts": "Real, signed contracts Upya reports as ENABLED or LOCKED.",
    "pipeline": "Real contracts approved in Upya but not signed. Nothing is owed on them yet.",
    "locked_contracts": "Real contracts Upya reports as LOCKED.",
    "locked_debt": "What is still owed on LOCKED contracts.",
    "paid_off": "Real contracts Upya reports as PAIDOFF.",
    "collected": "Confirmed payments (ACCEPTED or ASSIGNED) on real contracts, by the time Upya recorded, deposits included.",
    "deposits": "The part of collected that Upya marks as down payment.",
}


def reviewed():
    return UpyaContract.objects.filter(review=UpyaContract.REVIEW_REAL, missing_since__isnull=True)


def contracts():
    """Real contracts the customer has signed. Approved but unsigned ones are the pipeline, not the portfolio."""
    return reviewed().exclude(onboarding_status__in=NOT_SIGNED)


def pipeline():
    return reviewed().filter(onboarding_status__in=("Pending", "Approved"))


def differences() -> list[dict]:
    """Contracts where Upya's own payment list does not add up to Upya's own total. Shown, never corrected here."""
    out = []
    rows = reviewed().annotate(listed=Sum("payments__amount", filter=Q(
        payments__status__in=UpyaPayment.CONFIRMED_STATUSES, payments__missing_since__isnull=True)))
    for c in rows:
        gap = (c.total_paid or ZERO) - (c.listed or ZERO)
        if abs(gap) >= 1:
            out.append({"contract": c, "gap": gap, "upya_total": c.total_paid or ZERO, "payments": c.listed or ZERO})
    return out


def payments():
    """Confirmed money on real contracts. A reversed payment leaves this set as soon as Upya reports it."""
    return UpyaPayment.objects.filter(status__in=UpyaPayment.CONFIRMED_STATUSES, missing_since__isnull=True,
                                      contract__review=UpyaContract.REVIEW_REAL, contract__missing_since__isnull=True)


def unplaced():
    """Money Upya holds but has not put on a contract, so it is not counted yet. Payments on Test contracts are left out."""
    return UpyaPayment.objects.filter(missing_since__isnull=True).filter(
        Q(status="UNASSIGNED") | Q(status__in=UpyaPayment.CONFIRMED_STATUSES, contract__isnull=True)).exclude(
        contract__review=UpyaContract.REVIEW_TEST)


def coverage() -> dict:
    """What the totals leave out, so nobody mistakes a partial figure for the whole."""
    present = UpyaContract.objects.filter(missing_since__isnull=True)
    rows = present.aggregate(
        all=Count("id"), real=Count("id", filter=Q(review=UpyaContract.REVIEW_REAL)),
        test=Count("id", filter=Q(review=UpyaContract.REVIEW_TEST)), waiting=Count("id", filter=Q(review="")))
    rows["unmatched_payments"] = UpyaPayment.objects.filter(
        status__in=UpyaPayment.CONFIRMED_STATUSES, missing_since__isnull=True, contract__isnull=True).count()
    rows["complete"] = rows["waiting"] == 0 and rows["unmatched_payments"] == 0
    return rows


def _sum(queryset, field) -> Decimal:
    return queryset.aggregate(t=Sum(field))["t"] or ZERO


def portfolio_now() -> dict:
    real = contracts()
    live = real.filter(status__in=OPEN)
    received = payments()
    return {
        "outstanding": _sum(live, "remaining_debt"),
        "originated": _sum(real.exclude(status="CANCELLED"), "total_cost"),
        "open_contracts": live.count(),
        "locked_contracts": live.filter(status="LOCKED").count(),
        "locked_debt": _sum(live.filter(status="LOCKED"), "remaining_debt"),
        "paid_off": real.filter(status="PAIDOFF").count(),
        "pipeline": pipeline().count(),
        "collected": _sum(received, "amount"),
        "deposits": _sum(received.filter(is_down_payment=True), "amount"),
    }


def collected_between(start, end) -> dict:
    """[start, end) by the payment's own time in Upya, never by when Tenga copied it."""
    row = payments().filter(paid_at__gte=start, paid_at__lt=end).aggregate(
        total=Sum("amount"), count=Count("id"), deposits=Sum("amount", filter=Q(is_down_payment=True)))
    return {"total": row["total"] or ZERO, "count": row["count"], "deposits": row["deposits"] or ZERO}


def collected_before(moment) -> Decimal:
    return _sum(payments().filter(paid_at__lt=moment), "amount")


def collected_by(step: str, start, end) -> dict:
    """Cash per local hour (0-23), day (date) or month (first of month) in [start, end). Empty slots are left out."""
    key = {"hour": lambda t: t.hour, "day": lambda t: t.date(), "month": lambda t: t.date().replace(day=1)}[step]
    out: dict = {}
    for at, amount in payments().filter(paid_at__gte=start, paid_at__lt=end).values_list("paid_at", "amount"):
        slot = key(timezone.localtime(at))
        out[slot] = out.get(slot, ZERO) + amount
    return out


def day_start(day):
    return timezone.make_aware(datetime.combine(day, time.min), timezone.get_current_timezone())


def today_against_yesterday(now=None) -> dict:
    """Today so far beside yesterday up to the same local time."""
    now = now or timezone.now()
    start = day_start(timezone.localdate(now))
    return {"today": collected_between(start, now + timedelta(seconds=1)),
            "yesterday": collected_between(start - timedelta(days=1), now - timedelta(days=1) + timedelta(seconds=1))}


# ── daily history ────────────────────────────────────────────────────────────

def take_snapshot(now=None) -> PortfolioSnapshot | None:
    """Keep today's closing figures. The last successful sync of a local day is that day's close.

    Nothing is written while no contract has been marked real: an empty row would read as a portfolio of zero.
    """
    now = now or timezone.now()
    cover = coverage()
    if not cover["real"]:
        return None
    values = {k: str(v) for k, v in portfolio_now().items()}
    row, _ = PortfolioSnapshot.objects.update_or_create(
        day=timezone.localdate(now), version=METRICS_VERSION,
        defaults={"taken_at": now, "values": values, "coverage": cover})
    return row


def change_since(days: int, field="outstanding", now=None) -> dict | None:
    """Change against the close `days` ago. None when that day was not recorded, or other contracts counted then."""
    now = now or timezone.now()
    base = PortfolioSnapshot.objects.filter(day=timezone.localdate(now) - timedelta(days=days), version=METRICS_VERSION).first()
    if base is None or field not in base.values:
        return None
    if base.coverage.get("waiting") or base.coverage.get("test") != coverage()["test"]:
        return None  # the review changed since, so the difference would not be the customers'
    before, after = Decimal(base.values[field]), portfolio_now()[field]
    return {"before": before, "after": after, "difference": after - before, "day": base.day,
            "percent": ((after - before) * 100 / before).quantize(Decimal("0.1")) if before else None}
