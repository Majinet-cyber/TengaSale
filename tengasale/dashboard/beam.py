"""Tenga Beam: the figures behind the executive command centre.

Rules this module keeps:
- Every figure comes from a database aggregate over real records. Nothing is
  estimated, smoothed or filled in. A figure Tenga cannot work out reliably
  is returned as "not available" with the reason, never as a number.
- Every figure carries its kind (actual, expected or projected) and the exact
  formula, which the page shows on request (METRIC_DEFINITIONS).
- No customer names, phone numbers or ID numbers are read or returned. Beam
  is aggregates only, so it is safe for an office television.
- Lateness is worked out from each contract's due date on every refresh, not
  from the per-payment analytics snapshot, which does not move for a customer
  who has stopped paying.
- The whole snapshot is cached for CACHE_SECONDS, so screens refreshing every
  minute cost at most one computation per process per minute.
"""
from __future__ import annotations

from datetime import datetime, time, timedelta
from decimal import Decimal

from django.core.cache import cache
from django.db.models import Count, DecimalField, F, OuterRef, Q, Subquery, Sum, Value
from django.db.models.functions import Coalesce, Greatest
from django.utils import timezone

CACHE_SECONDS = 60
ZERO = Decimal("0")

OPEN_STATUSES = ("active", "overdue", "locked")
DEFAULTED_STATUSES = ("repossession_pending", "repossessed", "resold", "written_off")
NOT_STARTED_STATUSES = ("pending_activation", "cancelled")
AWAITING_REVIEW = ("submitted", "pending_review", "resubmitted")
NOT_SUBMITTED = ("draft", "started", "customer_details", "device_selection", "kyc", "kyc_capture",
                 "location", "location_details", "work", "work_details", "signature", "", "not_sent")

ACTUAL, EXPECTED, PROJECTED, UNAVAILABLE = "actual", "expected", "projected", "unavailable"

# What each figure means, exactly as computed below. Shown on the page.
METRIC_DEFINITIONS = {
    "cash_today": "Sum of payments confirmed paid today (local time), deposits and repayments.",
    "cash_week": "Sum of payments confirmed paid in the last 7 local days, today included.",
    "cash_month": "Sum of payments confirmed paid since the 1st of this month.",
    "deposits_today": "Part of today's cash that was deposits.",
    "repayments_today": "Part of today's cash that was repayments (everything that is not a deposit).",
    "capital_deployed": "Sum of cash prices of every phone on a started contract (not pending activation or cancelled).",
    "outstanding": "For open contracts (active, overdue, locked): contract total minus repayments minus confirmed deposits, never below zero, summed.",
    "expected_today": "Sum of the daily price of every open contract whose due date is today or later. It is what open daily plans ask for in a day, not a promise.",
    "collection_efficiency": "Repayments confirmed today divided by expected today.",
    "commissions_month": "Merchant and manager commissions created this month, excluding cancelled.",
    "applications_today": "Applications submitted today.",
    "awaiting_review": "Submitted applications nobody has claimed yet.",
    "in_review": "Applications an underwriter is reviewing now.",
    "approved_today": "Applications approved today (by review time).",
    "rejected_today": "Applications rejected today (by review time).",
    "activated_today": "Contracts whose deposit was confirmed today.",
    "active_contracts": "Contracts that are active, overdue or locked.",
    "completed_contracts": "Contracts fully paid.",
    "approval_rate_30d": "Approved divided by approved plus rejected, for decisions in the last 30 days.",
    "turnaround_30d": "Median hours from submission to decision, for decisions in the last 30 days.",
    "average_contract_value": "Average contract total of contracts started in the last 30 days.",
    "par_7": "Outstanding balance of open contracts at least 7 days past their due date, divided by all outstanding balance.",
    "par_30": "As PAR 7, for at least 30 days past due.",
    "par_90": "As PAR 7, for at least 90 days past due.",
    "overdue_balance": "Outstanding balance of open contracts past their due date.",
    "defaulted": "Contracts in repossession, repossessed, resold or written off.",
    "locked_devices": "Open contracts whose phone is reported locked by the lock provider.",
    "oldest_waiting": "Minutes since the oldest unclaimed application was submitted.",
    "payments_stuck": "Payments started more than 30 minutes ago and still not confirmed or failed.",
    "upya_attention": "Upya transfers that failed, are held or need reconciling.",
    "sms_failed_24h": "Text messages that failed in the last 24 hours.",
    "failed_sign_ins_1h": "Failed staff sign-ins in the last hour.",
}

NOT_AVAILABLE = {
    "gross_profit": "Needs the cost of each phone, which Tenga does not record yet.",
    "net_profit": "Needs operating costs, which Tenga does not record yet.",
    "operating_expenses": "No expense ledger in Tenga yet.",
    "portfolio_yield": "Needs funding cost and phone cost, which Tenga does not record yet.",
    "available_capital": "Needs the funding balance, which Tenga does not record yet.",
    "first_payment_default": "Needs a first-instalment due date per contract, which Tenga does not store yet.",
    "staff_online": "Tenga does not record staff activity times yet.",
}


def _local_day_start(day):
    return timezone.make_aware(datetime.combine(day, time.min), timezone.get_current_timezone())


def _metric(value, kind=ACTUAL, key=None, unit="mwk"):
    return {"value": value, "kind": kind, "unit": unit, "how": METRIC_DEFINITIONS.get(key, "")}


def _pct(numerator, denominator):
    if not denominator:
        return None
    return round(float(numerator) / float(denominator) * 100, 1)


def _money(value):
    return int((value or ZERO).quantize(Decimal("1")))


def _open_contracts_with_balance():
    from portal.models import PaymentContract, PaymentTransaction

    confirmed_deposits = (
        PaymentTransaction.objects.filter(
            payment_contract=OuterRef("pk"), payment_type=PaymentTransaction.TYPE_DEPOSIT,
            status=PaymentTransaction.STATUS_PAID, paid_at__isnull=False)
        .values("payment_contract").annotate(t=Sum("amount")).values("t")
    )
    money = DecimalField(max_digits=14, decimal_places=2)
    return PaymentContract.objects.filter(status__in=OPEN_STATUSES).annotate(
        deposit_in=Coalesce(Subquery(confirmed_deposits, output_field=money), Value(ZERO), output_field=money),
    ).annotate(
        balance=Greatest(
            F("total_amount") - F("amount_paid") - F("deposit_in"), Value(ZERO), output_field=money),
    )


def finance(today, now):
    from commissions.models import Commission
    from portal.models import PaymentContract, PaymentTransaction

    paid = PaymentTransaction.objects.filter(status=PaymentTransaction.STATUS_PAID, paid_at__isnull=False)
    day_start = _local_day_start(today)
    week_start = _local_day_start(today - timedelta(days=6))
    month_start = _local_day_start(today.replace(day=1))
    is_deposit = Q(payment_type=PaymentTransaction.TYPE_DEPOSIT)
    t = paid.aggregate(
        today=Sum("amount", filter=Q(paid_at__gte=day_start)),
        deposits_today=Sum("amount", filter=Q(paid_at__gte=day_start) & is_deposit),
        repayments_today=Sum("amount", filter=Q(paid_at__gte=day_start) & ~is_deposit),
        week=Sum("amount", filter=Q(paid_at__gte=week_start)),
        month=Sum("amount", filter=Q(paid_at__gte=month_start)),
    )
    deployed = PaymentContract.objects.exclude(status__in=NOT_STARTED_STATUSES).aggregate(t=Sum("cash_price"))["t"]
    open_rows = _open_contracts_with_balance()
    outstanding = open_rows.aggregate(t=Sum("balance"))["t"]
    expected = PaymentContract.objects.filter(status__in=OPEN_STATUSES).filter(
        Q(due_date__isnull=True) | Q(due_date__gte=today)).aggregate(t=Sum("daily_price"))["t"]
    commissions = Commission.objects.filter(created_at__gte=month_start).exclude(
        status=Commission.STATUS_CANCELLED).aggregate(t=Sum("amount"))["t"]
    return {
        "cash_today": _metric(_money(t["today"]), key="cash_today"),
        "deposits_today": _metric(_money(t["deposits_today"]), key="deposits_today"),
        "repayments_today": _metric(_money(t["repayments_today"]), key="repayments_today"),
        "cash_week": _metric(_money(t["week"]), key="cash_week"),
        "cash_month": _metric(_money(t["month"]), key="cash_month"),
        "capital_deployed": _metric(_money(deployed), key="capital_deployed"),
        "outstanding": _metric(_money(outstanding), key="outstanding"),
        "expected_today": _metric(_money(expected), EXPECTED, key="expected_today"),
        "collection_efficiency": _metric(_pct(t["repayments_today"] or 0, expected), key="collection_efficiency", unit="percent"),
        "commissions_month": _metric(_money(commissions), key="commissions_month"),
    }


def contracts(today, now):
    from applications.models import FinancingApplication
    from portal.models import PaymentContract, PaymentTransaction

    day_start = _local_day_start(today)
    since_30 = now - timedelta(days=30)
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
        for submitted, reviewed in apps.filter(
            status__in=("approved", "rejected"), reviewed_at__gte=since_30, submitted_at__isnull=False,
        ).values_list("submitted_at", "reviewed_at")[:5000]
        if reviewed and submitted and reviewed >= submitted
    )
    median = round(durations[len(durations) // 2], 1) if durations else None
    c = PaymentContract.objects.aggregate(
        active=Count("id", filter=Q(status__in=OPEN_STATUSES)),
        completed=Count("id", filter=Q(status="completed")),
        avg_value=Coalesce(Sum("total_amount", filter=Q(created_at__gte=since_30) & ~Q(status__in=NOT_STARTED_STATUSES)),
                           Value(ZERO), output_field=DecimalField(max_digits=16, decimal_places=2)),
        started_30=Count("id", filter=Q(created_at__gte=since_30) & ~Q(status__in=NOT_STARTED_STATUSES)),
    )
    activated_today = PaymentTransaction.objects.filter(
        payment_type=PaymentTransaction.TYPE_DEPOSIT, status=PaymentTransaction.STATUS_PAID,
        paid_at__gte=day_start).values("payment_contract").distinct().count()
    return {
        "applications_today": _metric(a["submitted_today"], key="applications_today", unit="count"),
        "awaiting_review": _metric(a["awaiting"], key="awaiting_review", unit="count"),
        "in_review": _metric(a["in_review"], key="in_review", unit="count"),
        "approved_today": _metric(a["approved_today"], key="approved_today", unit="count"),
        "rejected_today": _metric(a["rejected_today"], key="rejected_today", unit="count"),
        "activated_today": _metric(activated_today, key="activated_today", unit="count"),
        "active_contracts": _metric(c["active"], key="active_contracts", unit="count"),
        "completed_contracts": _metric(c["completed"], key="completed_contracts", unit="count"),
        "approval_rate_30d": _metric(_pct(a["approved_30"], a["approved_30"] + a["rejected_30"]), key="approval_rate_30d", unit="percent"),
        "turnaround_30d": _metric(median, key="turnaround_30d", unit="hours"),
        "average_contract_value": _metric(_money(c["avg_value"] / c["started_30"]) if c["started_30"] else None,
                                          key="average_contract_value"),
    }


def hourly(today, now):
    """Applications submitted and deposits confirmed per local hour today (24 values each)."""
    from applications.models import FinancingApplication
    from portal.models import PaymentTransaction

    day_start = _local_day_start(today)
    tz = timezone.get_current_timezone()
    submitted = [0] * 24
    for stamp in FinancingApplication.objects.filter(submitted_at__gte=day_start).values_list("submitted_at", flat=True):
        submitted[timezone.localtime(stamp, tz).hour] += 1
    activated = [0] * 24
    for stamp in PaymentTransaction.objects.filter(
            payment_type=PaymentTransaction.TYPE_DEPOSIT, status=PaymentTransaction.STATUS_PAID,
            paid_at__gte=day_start).values_list("paid_at", flat=True):
        activated[timezone.localtime(stamp, tz).hour] += 1
    return {"applications": submitted, "activations": activated, "current_hour": timezone.localtime(now, tz).hour}


def risk(today, now):
    from portal.models import PaymentContract

    rows = _open_contracts_with_balance()
    money = DecimalField(max_digits=16, decimal_places=2)

    r = rows.aggregate(
        total=Coalesce(Sum("balance"), Value(ZERO), output_field=money),
        overdue=Coalesce(Sum("balance", filter=Q(due_date__lt=today)), Value(ZERO), output_field=money),
        par7=Coalesce(Sum("balance", filter=Q(due_date__lte=today - timedelta(days=7))), Value(ZERO), output_field=money),
        par30=Coalesce(Sum("balance", filter=Q(due_date__lte=today - timedelta(days=30))), Value(ZERO), output_field=money),
        par90=Coalesce(Sum("balance", filter=Q(due_date__lte=today - timedelta(days=90))), Value(ZERO), output_field=money),
        locked=Count("id", filter=Q(device_lock_status=PaymentContract.LOCK_STATUS_LOCKED)),
    )
    defaulted = PaymentContract.objects.filter(status__in=DEFAULTED_STATUSES).count()
    by_district = list(
        rows.values("source_application__district").annotate(
            balance_sum=Sum("balance"),
            late_sum=Coalesce(Sum("balance", filter=Q(due_date__lte=today - timedelta(days=30))), Value(ZERO), output_field=money),
            contracts=Count("id"),
        ).order_by("-balance_sum")[:8]
    )
    districts = [{
        "district": row["source_application__district"] or "Not recorded",
        "contracts": row["contracts"],
        "outstanding": _money(row["balance_sum"]),
        "par_30": _pct(row["late_sum"], row["balance_sum"]),
    } for row in by_district]
    total = r["total"]
    return {
        "par_7": _metric(_pct(r["par7"], total), key="par_7", unit="percent"),
        "par_30": _metric(_pct(r["par30"], total), key="par_30", unit="percent"),
        "par_90": _metric(_pct(r["par90"], total), key="par_90", unit="percent"),
        "overdue_balance": _metric(_money(r["overdue"]), key="overdue_balance"),
        "defaulted": _metric(defaulted, key="defaulted", unit="count"),
        "locked_devices": _metric(r["locked"], key="locked_devices", unit="count"),
        "districts": districts,
    }


def operations(today, now):
    from accounts.models import LoginEvent
    from communications.models import SMSLog
    from portal.models import PaymentTransaction
    from upya_sync.models import UpyaOutboxItem
    from applications.models import FinancingApplication

    oldest = FinancingApplication.objects.filter(
        status__in=AWAITING_REVIEW, claimed_by__isnull=True, submitted_at__isnull=False,
    ).order_by("submitted_at").values_list("submitted_at", flat=True).first()
    stuck = PaymentTransaction.objects.filter(
        status__in=("pending", "processing"), created_at__lt=now - timedelta(minutes=30)).count()
    last_paid = PaymentTransaction.objects.filter(status=PaymentTransaction.STATUS_PAID).order_by(
        "-paid_at").values_list("paid_at", flat=True).first()
    upya = UpyaOutboxItem.objects.filter(
        status__in=[UpyaOutboxItem.ST_RECONCILE, UpyaOutboxItem.ST_FAILED, UpyaOutboxItem.ST_HELD]).count()
    sms_failed = SMSLog.objects.filter(status="failed", created_at__gte=now - timedelta(hours=24)).count()
    failed_sign_ins = LoginEvent.objects.filter(
        result__in=(LoginEvent.RESULT_FAILED, LoginEvent.RESULT_THROTTLED), created_at__gte=now - timedelta(hours=1)).count()
    return {
        "oldest_waiting": _metric(int((now - oldest).total_seconds() // 60) if oldest else 0, key="oldest_waiting", unit="minutes"),
        "payments_stuck": _metric(stuck, key="payments_stuck", unit="count"),
        "last_payment_at": timezone.localtime(last_paid).isoformat() if last_paid else None,
        "upya_attention": _metric(upya, key="upya_attention", unit="count"),
        "sms_failed_24h": _metric(sms_failed, key="sms_failed_24h", unit="count"),
        "failed_sign_ins_1h": _metric(failed_sign_ins, key="failed_sign_ins_1h", unit="count"),
    }


def snapshot(*, use_cache=True):
    """The whole Beam snapshot. Cached for CACHE_SECONDS."""
    key = f"beam:v1:{timezone.localdate().isoformat()}"
    if use_cache:
        cached = cache.get(key)
        if cached:
            return cached
    now = timezone.now()
    today = timezone.localdate()
    data = {
        "computed_at": timezone.localtime(now).isoformat(),
        "refresh_seconds": CACHE_SECONDS,
        "country": "MW",
        "currency": "MWK",
        "finance": finance(today, now),
        "contracts": contracts(today, now),
        "hourly": hourly(today, now),
        "risk": risk(today, now),
        "operations": operations(today, now),
        "not_available": NOT_AVAILABLE,
    }
    cache.set(key, data, CACHE_SECONDS)
    return data
