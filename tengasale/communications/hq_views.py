"""HQ: USSD sessions, payment intents and SMS outcomes in one place."""
from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Count
from django.shortcuts import get_object_or_404, redirect, render
from datetime import timedelta

from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from accounts.decorators import hq_required
from payments.models import USSDEvent, USSDPaymentIntent, USSDSessionLog

from .models import SMSLog
from .outbox import requeue_for_retry
from .providers import sms_config_status

SMS_FILTERS = {
    "attention": [SMSLog.STATUS_FAILED, SMSLog.STATUS_UNKNOWN, SMSLog.STATUS_PENDING_CONFIG],
    "waiting": [SMSLog.STATUS_QUEUED, SMSLog.STATUS_SENDING, SMSLog.STATUS_ACCEPTED, SMSLog.STATUS_SENT],
    "delivered": [SMSLog.STATUS_DELIVERED],
    "expired": [SMSLog.STATUS_EXPIRED, SMSLog.STATUS_CANCELLED],
}


@hq_required
def hq_communications(request):
    tab = request.GET.get("tab", "sms")
    if tab not in ("sms", "ussd", "payments"):
        tab = "sms"
    since = timezone.now() - timedelta(days=7)
    sms_counts = dict(SMSLog.objects.filter(created_at__gte=since).values_list("status").annotate(n=Count("id")))
    summary = {
        "sms_attention": SMSLog.objects.filter(status__in=SMS_FILTERS["attention"]).exclude(expires_at__lte=timezone.now()).count(),
        "sms_delivered_7d": sms_counts.get(SMSLog.STATUS_DELIVERED, 0),
        "sms_waiting": sum(sms_counts.get(s, 0) for s in SMS_FILTERS["waiting"]),
        "intents_review": USSDPaymentIntent.objects.filter(status=USSDPaymentIntent.STATUS_REVIEW).count(),
        "intents_open": USSDPaymentIntent.objects.filter(status__in=USSDPaymentIntent.OPEN_STATUSES).count(),
        "ussd_sessions_7d": USSDSessionLog.objects.filter(created_at__gte=since).values("session_id").distinct().count(),
    }
    context = {"tab": tab, "summary": summary, "sms_config": sms_config_status()}
    if tab == "sms":
        status_filter = request.GET.get("status", "attention" if summary["sms_attention"] else "")
        purpose = request.GET.get("purpose", "")
        qs = SMSLog.objects.all()
        if status_filter in SMS_FILTERS:
            qs = qs.filter(status__in=SMS_FILTERS[status_filter])
        if purpose:
            qs = qs.filter(purpose=purpose)
        context.update(
            page=Paginator(qs.only(
                "id", "phone_number", "purpose", "status", "provider", "environment", "created_at", "sent_at",
                "delivered_at", "failure_reason", "error_message", "attempts", "expires_at", "provider_message_id",
            ), 30).get_page(request.GET.get("page")),
            status_filter=status_filter,
            purpose=purpose,
            purposes=SMSLog.PURPOSE_CHOICES,
            filters=[("attention", "Needs attention"), ("waiting", "In progress"), ("delivered", "Delivered"), ("expired", "Expired"), ("", "All")],
        )
    elif tab == "ussd":
        context.update(
            logs=USSDSessionLog.objects.all()[:60],
            events=USSDEvent.objects.all()[:30],
        )
    else:
        context.update(intents=USSDPaymentIntent.objects.select_related("airtel_transaction")[:60])
    return render(request, "communications/hq_communications.html", context)


@hq_required
@require_POST
def hq_sms_retry(request, sms_id):
    sms = get_object_or_404(SMSLog, pk=sms_id)
    try:
        requeue_for_retry(sms, user=request.user)
        messages.success(request, "Message queued to send again.")
    except ValueError as exc:
        messages.error(request, str(exc))
    return redirect(reverse("hq_communications") + "?tab=sms")
