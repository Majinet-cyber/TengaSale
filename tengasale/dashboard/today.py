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


def collected(days: int = 1):
    from portal.models import PaymentTransaction

    start, end = period_bounds(days)
    row = PaymentTransaction.objects.filter(status="paid", paid_at__gte=start, paid_at__lt=end).aggregate(
        total=Sum("amount"), count=Count("id")
    )
    return row["total"] or Decimal("0"), row["count"] or 0


def oldest_age(queryset, field="created_at"):
    first = queryset.order_by(field).values_list(field, flat=True).first()
    return timezone.now() - first if first else None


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

    review_count, reconcile_count = review.count(), reconcile.count()
    attention = [
        {"key": "review", "label": "Applications awaiting review", "count": review_count,
         "age": oldest_age(review), "url_name": "hq_applications", "query": "status=awaiting_review"},
        {"key": "payments", "label": "Payments to match", "count": reconcile_count,
         "age": oldest_age(reconcile), "url_name": "hq_reconciliation", "query": ""},
        {"key": "ussd", "label": "USSD payments held for review", "count": ussd_review.count(),
         "age": oldest_age(ussd_review), "url_name": "hq_communications", "query": "tab=payments"},
        {"key": "products", "label": "Products to check", "count": len(products), "age": None,
         "url_name": "hq_products", "query": "status=attention"},
        {"key": "sms", "label": "Messages needing attention", "count": sms_attention.count(),
         "age": oldest_age(sms_attention), "url_name": "hq_communications", "query": "tab=sms&status=attention"},
    ]
    return {
        "days": days,
        "timezone": settings.TIME_ZONE,
        "collected_total": total,
        "collected_count": count,
        "awaiting_review": review_count,
        "to_reconcile": reconcile_count,
        "attention": [row for row in attention if row["count"]],
    }
