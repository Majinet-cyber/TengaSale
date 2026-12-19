"""Milestones: thresholds HQ chooses, reached only by reconciled Upya records.

A milestone is reached once. The date is the real date when Upya's records prove
it, otherwise the day Tenga first saw it, and the page says which. If corrections
take the figure back below the line the milestone is marked corrected, not deleted.
"""
from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

from django.db import transaction
from django.utils import timezone

from .models import Milestone


def _nth(dates, n):
    dates = sorted(d for d in dates if d)
    return dates[n - 1] if 0 < n <= len(dates) else None


def _on_time() -> tuple[Decimal | None, int]:
    """Share of what is owed that is not 30+ days behind, and how many contracts it rests on.

    Only contracts signed 60 or more days ago with due dates in Upya: newer ones have had no chance to fall behind.
    """
    from upya_sync import registers, reporting

    rows = list(reporting.contracts().filter(status__in=reporting.OPEN, signing_date__lte=timezone.now() - timedelta(days=60))
                .values_list("contract_number", "remaining_debt"))
    late = registers.arrears([n for n, _ in rows])
    rows = [(n, debt or Decimal("0")) for n, debt in rows if n in late]
    total = sum((debt for _, debt in rows), Decimal("0"))
    good = sum((debt for n, debt in rows if late[n]["days"] < 30), Decimal("0"))
    return ((good * 100 / total).quantize(Decimal("0.1")) if total else None), len(rows)


def _values() -> dict:
    """metric -> (value now, function giving the proven date for a threshold)."""
    from upya_sync import reporting

    signed = reporting.contracts().exclude(status="CANCELLED")
    paid_off = reporting.contracts().filter(status="PAIDOFF")
    total = reporting.portfolio_now()

    def cash_date(threshold):
        running = Decimal("0")
        for at, amount in reporting.payments().filter(paid_at__isnull=False).order_by("paid_at").values_list("paid_at", "amount"):
            running += amount
            if running >= threshold:
                return at
        return None

    return {
        Milestone.ON_TIME: (_on_time()[0], lambda t: None),
        Milestone.SIGNED: (Decimal(signed.count()), lambda t: _nth(signed.values_list("signing_date", flat=True), int(t))),
        Milestone.COLLECTED: (total["collected"], cash_date),
        Milestone.PAID_OFF: (Decimal(total["paid_off"]), lambda t: _nth(paid_off.values_list("paid_off_date", flat=True), int(t))),
        Milestone.OUTSTANDING: (total["outstanding"], lambda t: None),  # yesterday's balance cannot be proven
    }


def evaluate(now=None) -> int:
    """Run after a successful copy. Safe to repeat: a milestone is reached once. Returns how many are new.

    Waits while any contract is unreviewed: marking it Real later could move the date a line was crossed.
    """
    from upya_sync import reporting

    cover = reporting.coverage()
    if not cover["real"] or cover["waiting"]:
        return 0
    now, new, values, sample = now or timezone.now(), 0, _values(), _on_time()[1]
    with transaction.atomic():
        for m in Milestone.objects.select_for_update().filter(active=True):
            value, proven = values[m.metric]
            if value is None or (m.metric == Milestone.ON_TIME and sample < m.min_sample):
                continue
            if value >= m.threshold and m.status != Milestone.ACHIEVED:
                if m.achieved_at is None:
                    date = proven(m.threshold)
                    m.achieved_at, m.date_proven, m.observed_at = date or now, date is not None, now
                    m.observed_value, m.metrics_version = value, reporting.METRICS_VERSION
                    new += 1
                m.status, m.corrected_at = Milestone.ACHIEVED, None
            elif value < m.threshold and m.status == Milestone.ACHIEVED:
                m.status, m.corrected_at = Milestone.CORRECTED, now
            else:
                continue
            m.save()
    return new


def progress() -> dict:
    """Reached milestones, newest first, and the next one for each measure. Empty while nothing is verified."""
    from upya_sync import reporting

    cover = reporting.coverage()
    if not cover["real"]:
        return {"known": False, "reached": [], "next": []}
    values, sample = _values(), _on_time()[1]
    rows = list(Milestone.objects.filter(active=True))
    reached = sorted((m for m in rows if m.status == Milestone.ACHIEVED), key=lambda m: m.achieved_at, reverse=True)
    following = []
    for metric, (value, _proven) in values.items():
        if value is None:
            continue
        target = min((m for m in rows if m.metric == metric and m.threshold > value), key=lambda m: m.threshold, default=None)
        if target and not (metric == Milestone.ON_TIME and sample < target.min_sample):
            following.append({"label": target.label, "value": float(value) if metric == Milestone.ON_TIME else int(value),
                              "threshold": int(target.threshold), "money": target.is_money,
                              "percent": round(float(value / target.threshold * 100), 1)})
    return {"known": True,
            "reached": [{"label": m.label, "date": timezone.localtime(m.achieved_at).date().isoformat(), "proven": m.date_proven} for m in reached[:6]],
            "next": following}
