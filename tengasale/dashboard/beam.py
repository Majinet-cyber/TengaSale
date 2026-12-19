"""Tenga Beam: the figures behind the executive display.

Rules this module keeps:
- Money, contracts and lateness come only from Upya, through upya_sync.reporting, so Beam and HQ cannot disagree.
  Tenga's own records supply what Tenga owns: applications, decisions, commissions and messages.
- A figure that cannot be proven is None with a reason, never zero and never an estimate.
- No customer names, phone numbers, IMEIs or contract numbers are read or returned.
- The investor view is a smaller answer built on the server, not the same answer with parts hidden.
"""
from __future__ import annotations

from datetime import datetime, time, timedelta
from decimal import Decimal

from django.core.cache import cache
from django.db.models import Count, Q, Sum
from django.utils import timezone

CACHE_SECONDS = 60
ZERO = Decimal("0")
AWAITING_REVIEW = ("submitted", "pending_review", "resubmitted")
SMALL_GROUP = 3  # an investor never sees a group smaller than this

ACTUAL, EXPECTED = "actual", "expected"

METRIC_DEFINITIONS = {
    "outstanding": "What customers still owe on real, signed, open contracts: Upya remainingDebt.",
    "originated": "Full price of every real, signed contract that is not cancelled: Upya totalCost.",
    "cash_today": "Confirmed payments on real contracts since midnight, by Upya's payment time. Deposits included.",
    "cash_hour": "Confirmed payments in the last full clock hour.",
    "cash_week": "Confirmed payments in the last 7 days, today included.",
    "cash_month": "Confirmed payments since the 1st of this month.",
    "cash_total": "Every confirmed payment on real contracts so far.",
    "deposits_today": "The part of today's payments Upya marks as down payment.",
    "repayments_today": "Today's payments that are not deposits.",
    "due_today": "Amounts Upya schedules for today on open contracts. Contracts without due dates are not in it.",
    "repayment_rate": "Of all amounts due in the last 30 days, the share that has been paid.",
    "commissions_month": "Merchant and manager commissions created this month, cancelled ones excluded.",
    "active_contracts": "Real, signed contracts Upya reports as enabled or locked.",
    "completed_contracts": "Real contracts Upya reports as paid off.",
    "activated_today": "Real contracts signed in Upya today.",
    "waiting_signature": "Real contracts approved in Upya but not signed.",
    "average_contract_value": "Average full price of real contracts signed in the last 30 days.",
    "applications_today": "Applications submitted in Tenga today.",
    "awaiting_review": "Submitted applications nobody has claimed yet.",
    "in_review": "Applications an underwriter is reviewing now.",
    "approved_today": "Applications approved today.",
    "rejected_today": "Applications rejected today.",
    "approval_rate_30d": "Approved divided by approved plus rejected, last 30 days.",
    "turnaround_30d": "Median hours from submission to decision, last 30 days.",
    "par_1": "Still owed on contracts with any missed payment, divided by what is owed on all contracts that have due dates.",
    "par_7": "As above, oldest missed payment at least 7 days old.",
    "par_30": "As above, oldest missed payment at least 30 days old.",
    "par_90": "As above, oldest missed payment at least 90 days old.",
    "missing_now": "Money Upya still lists as missing on due dates that have passed.",
    "unknown_lateness": "Share of what is owed that sits on contracts with no due dates in Upya. Their lateness cannot be measured.",
    "locked_devices": "Signed contracts Upya reports as locked.",
    "oldest_waiting": "Minutes since the oldest unclaimed application was submitted.",
    "upya_attention": "Contracts that failed to reach Upya, are held or need checking.",
    "sms_failed_24h": "Text messages that failed in the last 24 hours.",
    "failed_sign_ins_1h": "Failed staff sign-ins in the last hour.",
}

NOT_AVAILABLE = {
    "Capital deployed": "Upya holds no phone cost for our contracts.",
    "Profit": "Needs phone cost and operating costs, which are not recorded.",
    "Available capital": "Needs the funding balance, which is not recorded.",
    "Map by district": "Upya's contracts carry no verified district.",
}


def _day_start(day):
    return timezone.make_aware(datetime.combine(day, time.min), timezone.get_current_timezone())


def _metric(value, kind=ACTUAL, key=None, unit="mwk"):
    return {"value": value, "kind": kind, "unit": unit, "how": METRIC_DEFINITIONS.get(key, "")}


def _pct(numerator, denominator):
    return round(float(numerator or 0) / float(denominator) * 100, 1) if denominator else None


def _money(value):
    return None if value is None else int(Decimal(value).quantize(Decimal("1")))


def source() -> dict:
    """Where the figures come from and whether they may be trusted right now."""
    from upya_sync import reporting
    from upya_sync.services import freshness

    fresh, cover = freshness(), reporting.coverage()
    last = fresh["last_success"]
    return {"last_sync": timezone.localtime(last.finished_at).isoformat() if last and last.finished_at else None,
            "stale": bool(fresh["is_stale"]), "real": cover["real"], "waiting": cover["waiting"], "test": cover["test"],
            "differences": len(reporting.differences()) if cover["real"] else 0}


def finance(today, now, known: bool) -> dict:
    from commissions.models import Commission
    from upya_sync import reporting
    from upya_sync.models import UpyaSchedule

    start, month = _day_start(today), _day_start(today.replace(day=1))
    end = now + timedelta(seconds=1)
    hour = timezone.localtime(now).replace(minute=0, second=0, microsecond=0)
    total = reporting.portfolio_now()
    day = reporting.collected_between(start, end)
    numbers = reporting.contracts().filter(status__in=reporting.OPEN).values("contract_number")
    due = UpyaSchedule.objects.filter(cancelled=False, contract_number__in=numbers)
    due_today = due.filter(due_at__gte=start, due_at__lt=start + timedelta(days=1)).aggregate(t=Sum("amount"))["t"]
    passed = due.filter(due_at__gte=start - timedelta(days=30), due_at__lt=start).aggregate(a=Sum("amount"), m=Sum("missing_amount"))
    commissions = Commission.objects.filter(created_at__gte=month).exclude(
        status=Commission.STATUS_CANCELLED).aggregate(t=Sum("amount"))["t"]
    figures = {
        "outstanding": total["outstanding"], "originated": total["originated"], "cash_total": total["collected"],
        "cash_today": day["total"], "deposits_today": day["deposits"], "repayments_today": day["total"] - day["deposits"],
        "cash_hour": reporting.collected_between(hour - timedelta(hours=1), hour)["total"],
        "cash_week": reporting.collected_between(start - timedelta(days=6), end)["total"],
        "cash_month": reporting.collected_between(month, end)["total"],
    }
    out = {key: _metric(_money(value) if known else None, key=key) for key, value in figures.items()}
    out["due_today"] = _metric(_money(due_today or 0) if known and due.exists() else None, EXPECTED, key="due_today")
    rate = _pct((passed["a"] or 0) - (passed["m"] or 0), passed["a"]) if known else None
    out["repayment_rate"] = _metric(rate, key="repayment_rate", unit="percent")
    out["commissions_month"] = _metric(_money(commissions or 0), key="commissions_month")
    change = next((c for c in (reporting.change_since(d) for d in (30, 7, 1)) if c), None) if known else None
    out["change"] = {"amount": _money(change["difference"]), "percent": float(change["percent"]) if change["percent"] is not None else None,
                     "since": change["day"].isoformat()} if change else None
    return out


def collections(today, now) -> dict:
    """Measured cash in clock hours today, days this month and the last 12 months. Nothing is spread or projected."""
    from upya_sync import reporting

    start, local = _day_start(today), timezone.localtime(now)
    hours = reporting.collected_by("hour", start, start + timedelta(days=1))
    days = reporting.collected_by("day", _day_start(today.replace(day=1)), start + timedelta(days=1))
    first = today.replace(day=1)
    months = []
    for _ in range(12):
        months.insert(0, first)
        first = (first - timedelta(days=1)).replace(day=1)
    by_month = reporting.collected_by("month", _day_start(months[0]), start + timedelta(days=1))
    return {
        "hour": [{"label": f"{h:02d}:00", "total": _money(hours.get(h, 0))} for h in range(local.hour + 1)],
        "day": [{"label": str(d), "total": _money(days.get(today.replace(day=d), 0))} for d in range(1, today.day + 1)],
        "month": [{"label": f"{m:%b %y}", "total": _money(by_month.get(m, 0))} for m in months],
    }


def contracts(today, now, known: bool) -> dict:
    from applications.models import FinancingApplication
    from upya_sync import reporting

    day_start, since_30 = _day_start(today), now - timedelta(days=30)
    apps = FinancingApplication.objects
    a = apps.aggregate(
        submitted_today=Count("id", filter=Q(submitted_at__gte=day_start)),
        awaiting=Count("id", filter=Q(status__in=AWAITING_REVIEW, claimed_by__isnull=True)),
        in_review=Count("id", filter=Q(status="under_review")),
        approved_today=Count("id", filter=Q(status="approved", reviewed_at__gte=day_start)),
        rejected_today=Count("id", filter=Q(status="rejected", reviewed_at__gte=day_start)),
        approved_30=Count("id", filter=Q(status="approved", reviewed_at__gte=since_30)),
        rejected_30=Count("id", filter=Q(status="rejected", reviewed_at__gte=since_30)),
    )
    durations = sorted(
        (reviewed - submitted).total_seconds() / 3600
        for submitted, reviewed in apps.filter(status__in=("approved", "rejected"), reviewed_at__gte=since_30,
                                               submitted_at__isnull=False).values_list("submitted_at", "reviewed_at")[:5000]
        if reviewed and submitted and reviewed >= submitted)
    signed = reporting.contracts().exclude(status="CANCELLED")
    total = reporting.portfolio_now()
    recent = signed.filter(signing_date__gte=since_30, total_cost__isnull=False).aggregate(t=Sum("total_cost"), n=Count("id"))

    def upya(value, key, unit="count"):
        return _metric(value if known else None, key=key, unit=unit)

    return {
        "active_contracts": upya(total["open_contracts"], "active_contracts"),
        "completed_contracts": upya(total["paid_off"], "completed_contracts"),
        "waiting_signature": upya(total["pipeline"], "waiting_signature"),
        "activated_today": upya(signed.filter(signing_date__gte=day_start, signing_date__lte=now).count(), "activated_today"),
        "average_contract_value": upya(_money(recent["t"] / recent["n"]) if recent["n"] else None, "average_contract_value", "mwk"),
        "applications_today": _metric(a["submitted_today"], key="applications_today", unit="count"),
        "awaiting_review": _metric(a["awaiting"], key="awaiting_review", unit="count"),
        "in_review": _metric(a["in_review"], key="in_review", unit="count"),
        "approved_today": _metric(a["approved_today"], key="approved_today", unit="count"),
        "rejected_today": _metric(a["rejected_today"], key="rejected_today", unit="count"),
        "approval_rate_30d": _metric(_pct(a["approved_30"], a["approved_30"] + a["rejected_30"]), key="approval_rate_30d", unit="percent"),
        "turnaround_30d": _metric(round(durations[len(durations) // 2], 1) if durations else None, key="turnaround_30d", unit="hours"),
    }


def risk(now, known: bool) -> dict:
    """Lateness from Upya's own due dates. Contracts without due dates are stated, never counted as on time."""
    from upya_sync import registers, reporting

    live = list(reporting.contracts().filter(status__in=reporting.OPEN).values_list("contract_number", "product_name", "remaining_debt"))
    late = registers.arrears([n for n, _p, _d in live], now)
    total = sum((d or ZERO for _n, _p, d in live), ZERO)
    dated = sum((d or ZERO for n, _p, d in live if n in late), ZERO)

    def par(days):
        return _pct(sum((d or ZERO for n, _p, d in live if n in late and late[n]["days"] >= days), ZERO), dated) if known else None

    phones: dict[str, dict] = {}
    for n, name, debt in live:
        row = phones.setdefault(name or "Not recorded", {"contracts": 0, "outstanding": ZERO, "dated": ZERO, "late": ZERO})
        row["contracts"] += 1
        row["outstanding"] += debt or ZERO
        if n in late:
            row["dated"] += debt or ZERO
            row["late"] += (debt or ZERO) if late[n]["days"] >= 30 else ZERO
    rows = sorted(phones.items(), key=lambda kv: -kv[1]["outstanding"])[:8]
    return {
        **{f"par_{d}": _metric(par(d), key=f"par_{d}", unit="percent") for d in (1, 7, 30, 90)},
        "missing_now": _metric(_money(sum((i["missing"] for i in late.values()), ZERO)) if known and late else None, key="missing_now"),
        "unknown_lateness": _metric(_pct(total - dated, total) if known else None, key="unknown_lateness", unit="percent"),
        "locked_devices": _metric(reporting.portfolio_now()["locked_contracts"] if known else None, key="locked_devices", unit="count"),
        "phones": [{"name": name, "contracts": r["contracts"], "outstanding": _money(r["outstanding"]), "par_30": _pct(r["late"], r["dated"])}
                   for name, r in rows],
    }


def operations(now) -> dict:
    from accounts.models import LoginEvent
    from applications.models import FinancingApplication
    from communications.models import SMSLog
    from upya_sync import reporting
    from upya_sync.models import UpyaOutboxItem

    oldest = FinancingApplication.objects.filter(
        status__in=AWAITING_REVIEW, claimed_by__isnull=True, submitted_at__isnull=False,
    ).order_by("submitted_at").values_list("submitted_at", flat=True).first()
    attention = UpyaOutboxItem.objects.filter(
        status__in=[UpyaOutboxItem.ST_RECONCILE, UpyaOutboxItem.ST_FAILED, UpyaOutboxItem.ST_HELD]).count()
    failed_sign_ins = LoginEvent.objects.filter(
        result__in=(LoginEvent.RESULT_FAILED, LoginEvent.RESULT_THROTTLED), created_at__gte=now - timedelta(hours=1)).count()
    recent = reporting.payments().filter(paid_at__isnull=False, paid_at__lte=now).order_by("-paid_at").values_list(
        "paid_at", "amount", "is_down_payment")[:8]
    return {
        "oldest_waiting": _metric(int((now - oldest).total_seconds() // 60) if oldest else 0, key="oldest_waiting", unit="minutes"),
        "upya_attention": _metric(attention, key="upya_attention", unit="count"),
        "sms_failed_24h": _metric(SMSLog.objects.filter(status="failed", created_at__gte=now - timedelta(hours=24)).count(),
                                  key="sms_failed_24h", unit="count"),
        "failed_sign_ins_1h": _metric(failed_sign_ins, key="failed_sign_ins_1h", unit="count"),
        "payments": [{"at": timezone.localtime(at).isoformat(), "amount": _money(amount), "deposit": deposit} for at, amount, deposit in recent],
    }


def snapshot(*, use_cache=True) -> dict:
    """Everything the internal display shows. Cached for CACHE_SECONDS."""
    from .milestones import progress

    key = f"beam:v2:{timezone.localdate().isoformat()}"
    if use_cache and (cached := cache.get(key)):
        return cached
    now, today = timezone.now(), timezone.localdate()
    src = source()
    known = src["real"] > 0
    data = {
        "computed_at": timezone.localtime(now).isoformat(), "refresh_seconds": CACHE_SECONDS, "country": "MW", "currency": "MWK",
        "source": src, "finance": finance(today, now, known), "collections": collections(today, now) if known else None,
        "contracts": contracts(today, now, known), "risk": risk(now, known), "operations": operations(now),
        "milestones": progress(), "not_available": NOT_AVAILABLE,
    }
    cache.set(key, data, CACHE_SECONDS)
    return data


INVESTOR_FINANCE = ("outstanding", "originated", "cash_today", "cash_month", "cash_total", "repayment_rate", "change")
INVESTOR_CONTRACTS = ("active_contracts", "completed_contracts", "average_contract_value")
INVESTOR_RISK = ("par_1", "par_7", "par_30", "par_90", "missing_now", "unknown_lateness")


def investor_snapshot() -> dict:
    """Totals only. Commissions, applications, sign-ins, single payments and small groups never leave the server."""
    full = snapshot()
    phones = [p for p in full["risk"]["phones"] if p["contracts"] >= SMALL_GROUP]
    return {
        **{k: full[k] for k in ("computed_at", "refresh_seconds", "country", "currency", "source", "milestones", "not_available")},
        "collections": {k: full["collections"][k] for k in ("day", "month")} if full["collections"] else None,
        "finance": {k: full["finance"][k] for k in INVESTOR_FINANCE},
        "contracts": {k: full["contracts"][k] for k in INVESTOR_CONTRACTS},
        "risk": {**{k: full["risk"][k] for k in INVESTOR_RISK}, "phones": phones},
    }


# ── while you were away ──────────────────────────────────────────────────────

AWAY_AFTER = timedelta(minutes=30)


def away(user) -> dict | None:
    """What Upya recorded between this person's last acknowledged visit and the last good copy.

    The window ends at the copy, not at the clock, so nothing later is missed or implied.
    """
    from upya_sync import reporting
    from upya_sync.services import freshness

    from .models import BeamVisit, Milestone

    last = freshness()["last_success"]
    if not last or not reporting.coverage()["real"]:
        return None
    until = last.started_at
    visit = BeamVisit.objects.filter(user=user).first()
    if visit is None:
        return {"first": True, "until": until.isoformat()}
    if until - visit.seen_until < AWAY_AFTER:
        return None
    money = reporting.collected_between(visit.seen_until, until)
    earlier = reporting.collected_before(visit.seen_until) - visit.collected  # late records, reversals, newly reviewed contracts
    signed = reporting.contracts().exclude(status="CANCELLED").filter(signing_date__gte=visit.seen_until, signing_date__lt=until).count()
    done = reporting.contracts().filter(status="PAIDOFF", paid_off_date__gte=visit.seen_until, paid_off_date__lt=until).count()
    reached = [m.label for m in Milestone.objects.filter(status=Milestone.ACHIEVED, observed_at__gte=visit.seen_until)[:5]]
    return {"first": False, "since": timezone.localtime(visit.seen_until).isoformat(), "until": timezone.localtime(until).isoformat(),
            "cash": _money(money["total"]), "earlier": _money(earlier), "payments": money["count"], "signed": signed, "completed": done, "milestones": reached}


def acknowledge(user, until) -> None:
    """Move this person's mark forward, never back and never past the last good copy."""
    from upya_sync import reporting
    from upya_sync.services import freshness

    from .models import BeamVisit

    last = freshness()["last_success"]
    if not last:
        return
    until = min(until, last.started_at)
    total = reporting.collected_before(until)
    _visit, created = BeamVisit.objects.get_or_create(user=user, defaults={"seen_until": until, "collected": total})
    if not created:
        BeamVisit.objects.filter(user=user, seen_until__lt=until).update(seen_until=until, collected=total)
