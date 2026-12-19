"""HQ "Today at a glance" (master brief §7).

Every figure is computed by the same function the destination page uses, so a
tapped count always opens exactly the records it counted. Period totals use the
reporting timezone (settings.TIME_ZONE); queues are counted as they stand now.
"""
from datetime import datetime, time, timedelta
from decimal import Decimal

from django.conf import settings
from django.db.models import Count, Q, Sum
from django.utils import timezone

AWAITING_REVIEW_STATUSES = ("submitted", "pending_review", "resubmitted")


def awaiting_review_queryset():
    from applications.models import FinancingApplication

    return FinancingApplication.objects.filter(status__in=AWAITING_REVIEW_STATUSES, claimed_by__isnull=True)


def reconciliation_queryset():
    """Payments HQ must match by hand: started but unconfirmed, or failed with no contract."""
    from portal.models import PaymentTransaction

    return PaymentTransaction.objects.filter(
        Q(status__in=["pending", "processing"]) | Q(payment_contract__isnull=True, status="failed")
    )


def period_bounds(days: int):
    """[start, end) of the last `days` local days, today included."""
    tz = timezone.get_current_timezone()
    today = timezone.localdate()
    start = timezone.make_aware(datetime.combine(today - timedelta(days=days - 1), time.min), tz)
    return start, start + timedelta(days=days)


def money_from_upya() -> bool:
    """True once Upya's contracts were really copied. From then on Upya is the only money source here:
    adding Tenga's own ledger to it would count the same payment twice."""
    from upya_sync.models import UpyaContract
    from upya_sync.services import last_success

    return last_success() is not None and UpyaContract.objects.exists()


def confirmed_payments(start, end):
    if money_from_upya():
        from upya_sync import reporting

        return reporting.payments().filter(paid_at__gte=start, paid_at__lt=end)
    from portal.models import PaymentTransaction

    return PaymentTransaction.objects.filter(status="paid", paid_at__gte=start, paid_at__lt=end)


def upya_contracts_to_review() -> int:
    from upya_sync.models import UpyaContract

    return UpyaContract.objects.filter(review="", missing_since__isnull=True).count()


def portfolio_from_upya() -> dict | None:
    """The overview's portfolio card from Upya's own figures, or None while there is no Upya copy."""
    if not money_from_upya():
        return None
    from upya_sync import reporting
    from upya_sync.services import freshness

    now, fresh = reporting.portfolio_now(), freshness()
    return {
        "outstanding": now["outstanding"], "enabled": now["open_contracts"] - now["locked_contracts"],
        "locked": now["locked_contracts"], "paid_off": now["paid_off"], "pipeline": now["pipeline"], "coverage": reporting.coverage(),
        "as_of": fresh["last_success"].finished_at, "is_stale": fresh["is_stale"],
    }


def latest_payments(limit: int = 6):
    """The newest confirmed payments, with the contract each one opens."""
    if not money_from_upya():
        return []
    from upya_sync import reporting

    return list(reporting.payments().filter(paid_at__isnull=False).select_related("contract").order_by("-paid_at")[:limit])


def collected(days: int = 1):
    start, end = period_bounds(days)
    row = confirmed_payments(start, end).aggregate(
        total=Sum("amount"), count=Count("id")
    )
    return row["total"] or Decimal("0"), row["count"] or 0


def daily_collected(days: int = 7):
    """Confirmed money per local day for the rolling window ending today (oldest first)."""
    start, end = period_bounds(days)
    tz = timezone.get_current_timezone()
    totals = {}
    for paid_at, amount in confirmed_payments(start, end).values_list("paid_at", "amount"):
        day = timezone.localtime(paid_at, tz).date()
        totals[day] = totals.get(day, Decimal("0")) + (amount or Decimal("0"))
    today = timezone.localdate()
    rows = []
    for offset in range(days - 1, -1, -1):
        day = today - timedelta(days=offset)
        rows.append({"date": day, "amount": totals.get(day, Decimal("0")), "is_today": offset == 0})
    peak = max((row["amount"] for row in rows), default=Decimal("0"))
    scale = int(nice_ceiling(peak))
    for row in rows:
        row["percent"] = int(row["amount"] * 100 / scale) if scale else 0
    return {"rows": rows, "scale": scale, "ticks": [scale * i // 3 for i in (3, 2, 1, 0)] if scale else [],
            "has_data": peak > 0}


def nice_ceiling(value):
    """Round a chart maximum up to 1, 2, 2.5, 5 or 10 times a power of ten (divisible by 3 steps)."""
    if not value:
        return Decimal("0")
    value = Decimal(value)
    magnitude = Decimal(10) ** (len(str(int(value))) - 1)
    for step in (Decimal("1.5"), Decimal("3"), Decimal("6"), Decimal("9"), Decimal("12")):
        if value <= step * magnitude:
            return step * magnitude
    return Decimal("15") * magnitude


def oldest_age(queryset, field="created_at"):
    first = queryset.order_by(field).values_list(field, flat=True).first()
    return timezone.now() - first if first else None


AWAITING_MATCH_STATUSES = ("approved", "approved_pending_device_lock", "imei_required")


def awaiting_match_queryset():
    """Approved cases whose physical phone has not been matched yet."""
    from applications.models import FinancingApplication

    return FinancingApplication.objects.filter(status__in=AWAITING_MATCH_STATUSES, imei_verified=False)


def today_at_a_glance(days: int = 1):
    from communications.hq_views import SMS_FILTERS
    from communications.models import SMSLog
    from deals.catalog import hq_catalogue
    from payments.models import USSDPaymentIntent

    total, count = collected(days)
    review = awaiting_review_queryset()
    reconcile = reconciliation_queryset()
    sms_attention = SMSLog.objects.filter(status__in=SMS_FILTERS["attention"]).exclude(expires_at__lte=timezone.now())
    products = hq_catalogue(status="attention")
    ussd_review = USSDPaymentIntent.objects.filter(status=USSDPaymentIntent.STATUS_REVIEW)

    from upya_sync.models import UpyaOutboxItem
    from applications.models import FinancingApplication

    transfers = UpyaOutboxItem.objects.filter(
        status__in=[UpyaOutboxItem.ST_RECONCILE, UpyaOutboxItem.ST_FAILED, UpyaOutboxItem.ST_HELD])
    awaiting_match = awaiting_match_queryset()
    from applications.services.device_recognition import MERCHANT_CONFIRMED_REASON

    merchant_confirmed = FinancingApplication.objects.filter(imei_verification_reason=MERCHANT_CONFIRMED_REASON)

    review_count, reconcile_count = review.count(), reconcile.count()
    reconcile_age, reconcile_url, reconcile_query = oldest_age(reconcile), "hq_reconciliation", ""
    if money_from_upya():
        from upya_sync import reporting

        unplaced = reporting.unplaced()
        reconcile_count, reconcile_age = unplaced.count(), oldest_age(unplaced, "paid_at")
        reconcile_url, reconcile_query = "hq_payment_collections", "period=year&show=other"
    attention = [
        {"key": "review", "label": "Review applications", "icon": "clipboard-check", "count": review_count,
         "age": oldest_age(review), "url_name": "hq_applications", "query": "status=awaiting_review"},
        {"key": "payments", "label": "Match payments", "icon": "receipt", "count": reconcile_count,
         "age": reconcile_age, "url_name": reconcile_url, "query": reconcile_query},
        {"key": "ussd", "label": "Review held USSD payments", "icon": "phone", "count": ussd_review.count(),
         "age": oldest_age(ussd_review), "url_name": "hq_communications", "query": "tab=payments"},
        {"key": "products", "label": "Check products", "icon": "tag", "count": len(products), "age": None,
         "url_name": "hq_products", "query": "status=attention"},
        {"key": "contracts", "label": "Mark Upya contracts Real or Test", "icon": "ui-checks",
         "count": upya_contracts_to_review(), "age": None, "url_name": "upya_review", "query": ""},
        {"key": "transfers", "label": "Fix Upya transfers", "icon": "arrow-left-right", "count": transfers.count(),
         "age": oldest_age(transfers), "url_name": "upya_outbox", "query": "status=attention"},
        {"key": "match", "label": "Phones waiting to be matched", "icon": "upc-scan", "count": awaiting_match.count(),
         "age": oldest_age(awaiting_match, "reviewed_at") if awaiting_match.exclude(reviewed_at=None).exists() else None,
         "url_name": "hq_applications", "query": "status=awaiting_match"},
        {"key": "confirmed", "label": "Check phones confirmed by merchant", "icon": "patch-question",
         "count": merchant_confirmed.count(), "age": None,
         "url_name": "hq_applications", "query": "status=merchant_confirmed"},
        {"key": "sms", "label": "Check failed messages", "icon": "chat-left-text", "count": sms_attention.count(),
         "age": oldest_age(sms_attention), "url_name": "hq_communications", "query": "tab=sms&status=attention"},
    ]
    return {
        "days": days,
        "timezone": settings.TIME_ZONE,
        "collected_total": total,
        "from_upya": money_from_upya(),
        "collected_count": count,
        "awaiting_review": review_count,
        "to_reconcile": reconcile_count,
        "reconcile_url": reconcile_url,
        "reconcile_query": reconcile_query,
        "latest": latest_payments(),
        "attention": [row for row in attention if row["count"]],
        "daily": daily_collected(7),
    }
