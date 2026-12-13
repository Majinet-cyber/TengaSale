import base64
import hmac
import json
import logging

from django.conf import settings
from django.contrib import messages
from django.db import IntegrityError, transaction
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from accounts.decorators import hq_required
from core.models import AuditLog

from .analytics import build_portfolio, reconcile_with_local
from .client import UpyaError, manage_configured
from .models import UpyaAsset, UpyaContract, UpyaPayment, UpyaSyncRun, UpyaWebhookDelivery
from .services import SyncAlreadyRunning, freshness, refresh_contract, run_sync

logger = logging.getLogger(__name__)


# ── Webhook ───────────────────────────────────────────────────────────────────

def _webhook_authentic(request) -> bool | None:
    """True/False when a secret is configured; None when none is configured."""
    api_key = str(getattr(settings, "UPYA_WEBHOOK_API_KEY", "") or "")
    header = str(getattr(settings, "UPYA_WEBHOOK_API_KEY_HEADER", "api-key") or "api-key")
    basic_user = str(getattr(settings, "UPYA_WEBHOOK_BASIC_USER", "") or "")
    basic_pass = str(getattr(settings, "UPYA_WEBHOOK_BASIC_PASSWORD", "") or "")
    if not api_key and not (basic_user and basic_pass):
        return None
    if api_key:
        sent = request.headers.get(header, "")
        if sent and hmac.compare_digest(sent.encode(), api_key.encode()):
            return True
    if basic_user and basic_pass:
        auth = request.headers.get("Authorization", "")
        if auth.startswith("Basic "):
            try:
                user, _, password = base64.b64decode(auth[6:]).decode().partition(":")
            except Exception:
                return False
            if hmac.compare_digest(user.encode(), basic_user.encode()) and hmac.compare_digest(password.encode(), basic_pass.encode()):
                return True
    return False


def _contract_number(event: dict) -> str:
    for path in (("contract", "contractNumber"), ("payment", "contractNumber"), ("asset", "contract", "contractNumber")):
        cur = event
        for part in path:
            cur = cur.get(part) if isinstance(cur, dict) else None
        if cur:
            return str(cur)
    return ""


@csrf_exempt
@require_POST
def upya_webhook(request):
    """
    Upya event receiver. Events are TRIGGERS: we re-read the contract from
    Upya's read API rather than trusting figures in the push, so a replayed or
    malformed event can never write money values Upya did not report.
    Answers {"status": "Success"} as Upya expects; duplicates are acknowledged
    without reprocessing (X-Webhook-Delivery-Id).
    """
    authentic = _webhook_authentic(request)
    if authentic is None:
        logger.error("Upya webhook rejected: no webhook secret configured")
        return JsonResponse({"status": "Rejected", "message": "Webhook authentication is not configured."}, status=503)
    if not authentic:
        logger.warning("Upya webhook rejected: authentication failed")
        return JsonResponse({"status": "Rejected"}, status=401)

    try:
        body = json.loads(request.body or b"[]")
    except ValueError:
        return JsonResponse({"status": "Rejected", "message": "Invalid JSON"}, status=400)
    if isinstance(body, dict) and body.get("test"):
        return JsonResponse({"status": "Success"})
    events = body if isinstance(body, list) else [body]

    header_id = request.headers.get("X-Webhook-Delivery-Id", "")
    for index, event in enumerate(e for e in events if isinstance(e, dict)):
        delivery_id = str(event.get("deliveryId") or header_id or "")
        if not delivery_id:
            continue
        if index and not event.get("deliveryId"):
            delivery_id = f"{delivery_id}:{index}"
        contract_number = _contract_number(event)
        try:
            with transaction.atomic():  # savepoint: a duplicate must not poison the request transaction
                delivery = UpyaWebhookDelivery.objects.create(
                    delivery_id=delivery_id[:80],
                    event_type=str(event.get("eventType") or "")[:40],
                    action=str(event.get("type") or "")[:40],
                    contract_number=contract_number[:60],
                    payload=event,
                )
        except IntegrityError:
            continue  # already received: acknowledge, do not reprocess

        outcome, error = "recorded", ""
        if contract_number and manage_configured():
            try:
                outcome = "refreshed" if refresh_contract(contract_number) else "not_found_in_upya"
            except UpyaError as exc:
                outcome, error = "refresh_failed", str(exc)[:255]
            except Exception:
                logger.exception("Upya webhook refresh crashed for %s", contract_number)
                outcome, error = "refresh_failed", "Unexpected error; the next scheduled sync will catch up."
        elif contract_number:
            outcome = "awaiting_sync"
        delivery.outcome, delivery.error, delivery.processed_at = outcome, error, timezone.now()
        delivery.save(update_fields=["outcome", "error", "processed_at"])
    return JsonResponse({"status": "Success"})


# ── HQ: integration health centre ───────────────────────────────────────────

@hq_required
def integration_health(request):
    fresh = freshness()
    recent_runs = UpyaSyncRun.objects.select_related("triggered_by")[:12]
    deliveries = UpyaWebhookDelivery.objects.all()[:10]
    context = {
        "title": "Upya connection",
        "page_heading": "Upya connection",
        "configured": manage_configured(),
        "webhook_secured": bool(getattr(settings, "UPYA_WEBHOOK_API_KEY", "") or getattr(settings, "UPYA_WEBHOOK_BASIC_USER", "")),
        "fresh": fresh,
        "runs": recent_runs,
        "deliveries": deliveries,
        "counts": {
            "contracts": UpyaContract.objects.count(),
            "payments": UpyaPayment.objects.count(),
            "assets": UpyaAsset.objects.count(),
            "clients": UpyaContract.objects.exclude(client_number="").values("client_number").distinct().count(),
        },
        "discrepancies": reconcile_with_local()[:50] if UpyaContract.objects.exists() else [],
        "webhook_url": request.build_absolute_uri("/integrations/upya/webhook/"),
    }
    return render(request, "upya_sync/health.html", context)


@hq_required(sensitive=True)
@require_POST
def manual_refresh(request):
    if not manage_configured():
        messages.error(request, "Upya isn't connected yet. Add the Upya Manage username and password in the server settings.")
        return redirect("upya_health")
    full = request.POST.get("mode") == "full"
    try:
        run = run_sync(full=full, trigger="manual", user=request.user)
    except SyncAlreadyRunning:
        messages.info(request, "A refresh is already running. This page will show the result when it finishes.")
        return redirect("upya_health")
    AuditLog.objects.create(
        user=request.user, action="upya_manual_sync", object_type="UpyaSyncRun", object_id=str(run.pk),
        detail={"mode": run.mode, "status": run.status},
    )
    if run.status == UpyaSyncRun.STATUS_SUCCESS:
        messages.success(request, "Portfolio refreshed from Upya.")
    elif run.status == UpyaSyncRun.STATUS_PARTIAL:
        messages.warning(request, "Refreshed partly. Some data could not be fetched; details below.")
    else:
        messages.error(request, "Couldn't reach Upya. Your last good data is still shown; details below.")
    return redirect("upya_health")


@hq_required
def portfolio(request):
    data = build_portfolio()
    return render(request, "upya_sync/portfolio.html", {
        "title": "Portfolio", "page_heading": "Portfolio", "p": data, "fresh": freshness(),
        "configured": manage_configured(),
    })


# ── HQ: outbound Upya work (onboarding transfers) ────────────────────────────

@hq_required
def outbox_worklist(request):
    from core.operating_mode import current_mode, upya_writes_allowed

    from .models import UpyaOutboxItem

    if request.method == "POST":
        item = UpyaOutboxItem.objects.filter(pk=request.POST.get("item_id")).first()
        if item and item.status != UpyaOutboxItem.ST_SUCCEEDED:
            # Safe: every attempt looks the record up in Upya before any create.
            item.status = UpyaOutboxItem.ST_PENDING
            item.next_attempt_at = timezone.now()
            item.save(update_fields=["status", "next_attempt_at", "updated_at"])
            from core.models import AuditLog

            AuditLog.objects.create(user=request.user, action="upya_outbox_retry",
                                    object_type="UpyaOutboxItem", object_id=str(item.pk), detail={})
            messages.success(request, "Queued. It will check Upya first, then continue.")
        return redirect(f"{request.path}?status={request.GET.get('status', '')}")

    status = request.GET.get("status", "")
    items = UpyaOutboxItem.objects.select_related("application").order_by("-updated_at")
    if status == "attention":
        items = items.filter(status__in=[UpyaOutboxItem.ST_RECONCILE, UpyaOutboxItem.ST_FAILED, UpyaOutboxItem.ST_HELD])
    elif status:
        items = items.filter(status=status)
    return render(request, "upya_sync/outbox.html", {
        "page_heading": "Upya transfers",
        "items": items[:200],
        "status": status,
        "mode": current_mode(),
        "writes_allowed": upya_writes_allowed(),
    })
