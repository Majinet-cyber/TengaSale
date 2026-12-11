"""Background processing for USSD payment intents.

Run by `manage.py tenga_worker` (or `process_ussd_intents --once`).

PENDING            -> claim -> Airtel collection request (prompt on the handset)
AWAITING_PROVIDER  -> Airtel callback (if Tenga receives one) or enquiry
PROVIDER_CONFIRMED -> Upya checkStatus until Upya reports it ACCEPTED
ALLOCATED          -> done; Upya sends its own receipt to the customer

Nothing here invents a confirmation. Anything ambiguous goes to REVIEW for
an operator, and is never retried automatically.
"""
from __future__ import annotations

import logging
from datetime import timedelta

from django.conf import settings
from django.db.models import F
from django.utils import timezone

from .models import AirtelTransaction, USSDPaymentIntent
from .ussd import ussd_payments_ready

logger = logging.getLogger(__name__)

PROVIDER_CHECK_EVERY = timedelta(seconds=60)
PROVIDER_GIVE_UP_AFTER = timedelta(minutes=30)
ALLOCATION_CHECK_EVERY = timedelta(minutes=2)
UPYA_ACCEPTED = {"ACCEPTED", "SUCCESS", "SUCCESSFUL", "COMPLETED"}
UPYA_REJECTED = {"REJECTED", "FAILED", "DECLINED"}


def _set(intent, **fields):
    for name, value in fields.items():
        setattr(intent, name, value)
    intent.save(update_fields=[*fields.keys(), "updated_at"])


def expire_unstarted(now=None):
    now = now or timezone.now()
    return USSDPaymentIntent.objects.filter(
        status=USSDPaymentIntent.STATUS_PENDING, expires_at__lt=now,
    ).update(status=USSDPaymentIntent.STATUS_EXPIRED, last_error="Not started in time; no prompt was sent.", updated_at=now)


def initiate_pending(limit=20, collection_service=None):
    now = timezone.now()
    expire_unstarted(now)
    ids = list(USSDPaymentIntent.objects.filter(status=USSDPaymentIntent.STATUS_PENDING).order_by("created_at").values_list("pk", flat=True)[:limit])
    done = []
    for pk in ids:
        claimed = USSDPaymentIntent.objects.filter(pk=pk, status=USSDPaymentIntent.STATUS_PENDING).update(
            status=USSDPaymentIntent.STATUS_INITIATING, attempts=F("attempts") + 1, updated_at=timezone.now(),
        )
        if not claimed:
            continue
        intent = USSDPaymentIntent.objects.get(pk=pk)
        done.append(_initiate(intent, collection_service))
    return done


def _initiate(intent, collection_service=None):
    if not ussd_payments_ready():
        _set(intent, status=USSDPaymentIntent.STATUS_FAILED, last_error="USSD payments were switched off before the prompt; nothing was sent.")
        return intent
    if collection_service is None:
        from .airtel_services import AirtelCollectionService

        collection_service = AirtelCollectionService()
    try:
        tx = collection_service.initiate_collection_payment(
            msisdn=intent.phone_number,
            amount=intent.amount,
            purpose=AirtelTransaction.PURPOSE_UPYA_REPAYMENT,
            idempotency_key=f"ussd-intent:{intent.pk}",
            payer_reference=intent.contract_number,
        )
    except ValueError as exc:
        _set(intent, status=USSDPaymentIntent.STATUS_FAILED, last_error=str(exc)[:300])
        return intent
    except Exception as exc:
        # The request may or may not have reached Airtel. Do not retry.
        logger.exception("ussd_intent_initiation_error intent=%s", intent.pk)
        _set(intent, status=USSDPaymentIntent.STATUS_REVIEW, last_error=f"Initiation error ({exc.__class__.__name__}); check Airtel before acting.")
        return intent
    fields = {"airtel_transaction": tx, "initiated_at": timezone.now(), "provider_reference": tx.internal_reference}
    if tx.status in (AirtelTransaction.STATUS_INITIATED, AirtelTransaction.STATUS_PENDING):
        fields.update(status=USSDPaymentIntent.STATUS_AWAITING_PROVIDER, next_check_at=timezone.now() + PROVIDER_CHECK_EVERY)
    elif tx.status == AirtelTransaction.STATUS_SUCCESS:
        fields.update(status=USSDPaymentIntent.STATUS_PROVIDER_CONFIRMED, provider_confirmed_at=timezone.now(), next_check_at=timezone.now())
    elif tx.status == AirtelTransaction.STATUS_DRY_RUN:
        fields.update(status=USSDPaymentIntent.STATUS_REVIEW, last_error="Airtel dry-run mode: no prompt was sent.")
    elif tx.status == AirtelTransaction.STATUS_UNKNOWN:
        fields.update(status=USSDPaymentIntent.STATUS_REVIEW, last_error="Airtel response was ambiguous; check before acting.")
    else:
        fields.update(status=USSDPaymentIntent.STATUS_FAILED, last_error=(tx.failure_reason or f"Airtel status {tx.status}")[:300])
    _set(intent, **fields)
    logger.info("ussd_intent_initiated intent=%s status=%s correlation=%s", intent.pk, intent.status, intent.correlation_id)
    return intent


def track_open(limit=50, enquiry_service=None, gateway=None):
    now = timezone.now()
    results = []
    due = USSDPaymentIntent.objects.filter(
        status__in=[USSDPaymentIntent.STATUS_AWAITING_PROVIDER, USSDPaymentIntent.STATUS_PROVIDER_CONFIRMED],
        next_check_at__lte=now,
    ).select_related("airtel_transaction").order_by("next_check_at")[:limit]
    for intent in due:
        if intent.status == USSDPaymentIntent.STATUS_AWAITING_PROVIDER:
            results.append(_track_provider(intent, now, enquiry_service))
        else:
            results.append(_track_allocation(intent, now, gateway))
    return results


def _track_provider(intent, now, enquiry_service=None):
    tx = intent.airtel_transaction
    if tx is None:
        _set(intent, status=USSDPaymentIntent.STATUS_REVIEW, last_error="No Airtel transaction linked.")
        return intent
    if tx.status in (AirtelTransaction.STATUS_INITIATED, AirtelTransaction.STATUS_PENDING, AirtelTransaction.STATUS_UNKNOWN):
        try:
            if enquiry_service is None:
                from .airtel_services import AirtelTransactionEnquiryService

                enquiry_service = AirtelTransactionEnquiryService()
            tx = enquiry_service.enquire(tx.internal_reference)
        except Exception:
            logger.exception("ussd_intent_enquiry_failed intent=%s", intent.pk)
    if tx.status == AirtelTransaction.STATUS_SUCCESS:
        _set(intent, status=USSDPaymentIntent.STATUS_PROVIDER_CONFIRMED, provider_confirmed_at=now, next_check_at=now)
    elif tx.status in (AirtelTransaction.STATUS_FAILED, AirtelTransaction.STATUS_EXPIRED, AirtelTransaction.STATUS_REVERSED):
        _set(intent, status=USSDPaymentIntent.STATUS_FAILED, last_error=(tx.failure_reason or f"Airtel status {tx.status}")[:300])
    elif intent.initiated_at and now - intent.initiated_at > PROVIDER_GIVE_UP_AFTER:
        _set(intent, status=USSDPaymentIntent.STATUS_REVIEW, last_error="No final Airtel result after 30 minutes.")
    else:
        _set(intent, next_check_at=now + PROVIDER_CHECK_EVERY)
    return intent


def _track_allocation(intent, now, gateway=None):
    tx = intent.airtel_transaction
    provider_id = (tx.airtel_money_id or tx.airtel_transaction_id or "") if tx else ""
    if not provider_id:
        _set(intent, status=USSDPaymentIntent.STATUS_REVIEW, last_error="Airtel success has no provider transaction id to check with Upya.")
        return intent
    try:
        if gateway is None:
            from integrations.upya import UpyaPaymentGateway

            gateway = UpyaPaymentGateway()
        reply = gateway.check_payment_status({"transactionId": provider_id}) or {}
        status = str(reply.get("status") or "").upper()
    except Exception as exc:
        status = ""
        intent.last_error = f"Upya status check failed ({exc.__class__.__name__})."[:300]
    timeout = timedelta(minutes=getattr(settings, "USSD_ALLOCATION_TIMEOUT_MINUTES", 60))
    if status in UPYA_ACCEPTED:
        _set(intent, status=USSDPaymentIntent.STATUS_ALLOCATED, allocated_at=now, upya_status=status, last_error="")
    elif status in UPYA_REJECTED:
        _set(intent, status=USSDPaymentIntent.STATUS_REVIEW, upya_status=status, last_error="Airtel took the money but Upya rejected the allocation.")
    elif intent.provider_confirmed_at and now - intent.provider_confirmed_at > timeout:
        _set(intent, status=USSDPaymentIntent.STATUS_REVIEW, upya_status=status, last_error="Upya has not shown this payment; allocate manually.")
    else:
        _set(intent, upya_status=status, last_error=intent.last_error, next_check_at=now + ALLOCATION_CHECK_EVERY)
    return intent


def run_once():
    started = initiate_pending()
    tracked = track_open()
    return {"initiated": len(started), "tracked": len(tracked)}
