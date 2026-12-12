"""Durable SMS outbox.

queue_sms() writes a row. dispatch_one() claims a row with a conditional
UPDATE (so two workers, or the inline attempt and a worker, never both send
it), calls the provider once and records the outcome. The worker command
(`manage.py tenga_worker`) drains the queue and retries with backoff.

Rules:
* Delivery is recorded only from the provider's delivery report.
* A timeout after the request may have reached the provider is "unknown"
  and is never resent automatically.
* Expired messages (old OTPs, stale reminders) are never sent.
"""
from __future__ import annotations

import hashlib
import logging
import uuid
from datetime import timedelta

from django.db import IntegrityError, transaction
from django.db.models import F, Q
from django.utils import timezone

from .models import SMSDeliveryReport, SMSLog
from .providers import (
    OUTCOME_ACCEPTED,
    OUTCOME_CONFIG,
    OUTCOME_FAILED,
    OUTCOME_RETRY,
    OUTCOME_UNKNOWN,
    get_sms_provider,
)

logger = logging.getLogger(__name__)

# How long each kind of message stays worth sending.
DEFAULT_TTL = {
    SMSLog.PURPOSE_OTP: timedelta(minutes=10),
    SMSLog.PURPOSE_BALANCE: timedelta(minutes=30),
    SMSLog.PURPOSE_DUE_REMINDER: timedelta(hours=12),
    SMSLog.PURPOSE_PAYMENT_DUE_TODAY: timedelta(hours=8),
    SMSLog.PURPOSE_ARREARS_REMINDER: timedelta(hours=12),
    SMSLog.PURPOSE_PAYMENT_CONFIRMATION: timedelta(hours=24),
    SMSLog.PURPOSE_APPROVAL: timedelta(hours=24),
}
RETRY_BACKOFF = [timedelta(seconds=30), timedelta(minutes=2), timedelta(minutes=10)]
STALE_CLAIM_AFTER = timedelta(minutes=5)

# Africa's Talking delivery report status -> outbox status.
AT_REPORT_STATUS = {
    "sent": SMSLog.STATUS_SENT,
    "submitted": SMSLog.STATUS_SENT,
    "buffered": SMSLog.STATUS_SENT,
    "success": SMSLog.STATUS_DELIVERED,
    "rejected": SMSLog.STATUS_FAILED,
    "failed": SMSLog.STATUS_FAILED,
    "absentsubscriber": SMSLog.STATUS_FAILED,
    "expired": SMSLog.STATUS_FAILED,
}


def normalize_phone(phone):
    from .services import normalize_malawi_phone

    return normalize_malawi_phone(phone)


def queue_sms(phone_number, message, purpose=SMSLog.PURPOSE_GENERAL, *, dedupe_key=None, expires_at=None,
              dispatch_now=False, language="ny", correlation_id="", **links):
    """Queue one message. With dedupe_key, a second call returns the first row."""
    phone = normalize_phone(phone_number)
    if dedupe_key:
        existing = SMSLog.objects.filter(dedupe_key=dedupe_key).first()
        if existing:
            return existing
    if expires_at is None:
        expires_at = timezone.now() + DEFAULT_TTL.get(purpose, timedelta(hours=24))
    provider = get_sms_provider()
    config_errors = provider.config_errors()
    try:
        with transaction.atomic():
            sms = SMSLog.objects.create(
                phone_number=phone,
                message=message,
                purpose=purpose,
                language=language or "ny",
                dedupe_key=dedupe_key or None,
                expires_at=expires_at,
                provider=provider.name,
                environment=getattr(provider, "environment", "") or "",
                status=SMSLog.STATUS_PENDING_CONFIG if config_errors else SMSLog.STATUS_QUEUED,
                error_message=" ".join(config_errors) or None,
                correlation_id=(correlation_id or uuid.uuid4().hex[:16])[:40],
                **links,
            )
    except IntegrityError:
        if dedupe_key:
            return SMSLog.objects.get(dedupe_key=dedupe_key)
        raise
    if dispatch_now and not config_errors:
        # Inline first attempt keeps OTP latency low; it runs only after the
        # surrounding transaction commits, so a rolled-back request sends
        # nothing. If it is interrupted, the claim goes stale and the worker
        # marks it unknown rather than resending.
        sms_id = sms.pk
        transaction.on_commit(lambda: dispatch_one(sms_id))
    return sms


def _claim(sms_id, now):
    return SMSLog.objects.filter(
        Q(next_attempt_at__isnull=True) | Q(next_attempt_at__lte=now),
        pk=sms_id,
        status=SMSLog.STATUS_QUEUED,
    ).update(status=SMSLog.STATUS_SENDING, claimed_at=now, attempts=F("attempts") + 1)


def dispatch_one(sms_id, provider=None):
    now = timezone.now()
    if not _claim(sms_id, now):
        return SMSLog.objects.filter(pk=sms_id).first()
    sms = SMSLog.objects.get(pk=sms_id)
    if sms.is_expired:
        _finish(sms, SMSLog.STATUS_EXPIRED, error="Expired before it could be sent; not sent.")
        return sms
    provider = provider or get_sms_provider()
    result = provider.send(sms.phone_number, sms.message)
    sms.provider = provider.name
    sms.environment = getattr(provider, "environment", "") or ""
    sms.provider_message_id = result.provider_message_id or sms.provider_message_id
    sms.provider_status_code = result.status_code
    sms.provider_status = result.status_text
    sms.cost = result.cost or sms.cost
    fields = ["provider", "environment", "provider_message_id", "provider_status_code", "provider_status", "cost"]
    if result.outcome == OUTCOME_ACCEPTED:
        sms.status = SMSLog.STATUS_ACCEPTED
        sms.sent_at = timezone.now()
        sms.error_message = ""
        fields += ["status", "sent_at", "error_message"]
    elif result.outcome == OUTCOME_RETRY and sms.attempts < sms.max_attempts:
        sms.status = SMSLog.STATUS_QUEUED
        sms.next_attempt_at = timezone.now() + RETRY_BACKOFF[min(sms.attempts - 1, len(RETRY_BACKOFF) - 1)]
        sms.error_message = result.error[:500]
        fields += ["status", "next_attempt_at", "error_message"]
    elif result.outcome == OUTCOME_CONFIG:
        sms.status = SMSLog.STATUS_PENDING_CONFIG
        sms.error_message = result.error[:500]
        # A configuration miss is not a real attempt.
        sms.attempts = max(sms.attempts - 1, 0)
        fields += ["status", "error_message", "attempts"]
    elif result.outcome == OUTCOME_UNKNOWN:
        sms.status = SMSLog.STATUS_UNKNOWN
        sms.error_message = result.error[:500]
        fields += ["status", "error_message"]
    else:  # OUTCOME_FAILED, or retries exhausted
        sms.status = SMSLog.STATUS_FAILED
        sms.error_message = (result.error or "Not sent.")[:500]
        sms.failure_reason = (result.status_text or sms.failure_reason)[:120]
        fields += ["status", "error_message", "failure_reason"]
    sms.save(update_fields=fields)
    logger.info(
        "sms_dispatch id=%s purpose=%s outcome=%s status=%s attempts=%s",
        sms.pk, sms.purpose, result.outcome, sms.status, sms.attempts,
    )
    return sms


def _finish(sms, status, error=""):
    sms.status = status
    sms.error_message = error
    sms.save(update_fields=["status", "error_message"])


def recover_stale_claims(now=None):
    """A row left in 'sending' means a worker died mid-call: it may have been sent."""
    now = now or timezone.now()
    return SMSLog.objects.filter(status=SMSLog.STATUS_SENDING, claimed_at__lt=now - STALE_CLAIM_AFTER).update(
        status=SMSLog.STATUS_UNKNOWN,
        error_message="Worker stopped during the provider call; check the provider before retrying.",
    )


def expire_stale(now=None):
    now = now or timezone.now()
    return SMSLog.objects.filter(
        status__in=[SMSLog.STATUS_QUEUED, SMSLog.STATUS_PENDING_CONFIG], expires_at__lte=now
    ).update(status=SMSLog.STATUS_EXPIRED, error_message="Expired before it could be sent; not sent.")


def dispatch_due(limit=50, provider=None):
    now = timezone.now()
    recover_stale_claims(now)
    expire_stale(now)
    ids = list(
        SMSLog.objects.filter(Q(next_attempt_at__isnull=True) | Q(next_attempt_at__lte=now), status=SMSLog.STATUS_QUEUED)
        .order_by("created_at")
        .values_list("pk", flat=True)[:limit]
    )
    provider = provider or (get_sms_provider() if ids else None)
    results = [dispatch_one(pk, provider=provider) for pk in ids]
    return [sms for sms in results if sms is not None]


def requeue_for_retry(sms, user=None):
    """HQ 'retry' button. Refuses anything that could double-send unsafely."""
    if not sms.can_retry:
        raise ValueError("This message cannot be retried (already sent, delivered or expired).")
    updated = SMSLog.objects.filter(pk=sms.pk, status=sms.status).update(
        status=SMSLog.STATUS_QUEUED, next_attempt_at=timezone.now(), max_attempts=F("attempts") + 1,
    )
    if not updated:
        raise ValueError("The message changed while you were looking at it. Refresh and try again.")
    try:
        from core.models import AuditLog

        AuditLog.objects.create(
            user=user, action="sms_retry_requested", object_type="SMSLog", object_id=str(sms.pk),
            detail=f"previous_status={sms.status} purpose={sms.purpose}",
        )
    except Exception:
        logger.exception("sms_retry_audit_failed id=%s", sms.pk)
    sms.refresh_from_db()
    return sms


def record_delivery_report(data, provider="africastalking"):
    """Store an Africa's Talking delivery report and apply it if it moves the row forward."""
    message_id = str(data.get("id") or "").strip()[:120]
    status_raw = str(data.get("status") or "").strip()
    if not message_id or not status_raw:
        raise ValueError("Delivery report needs id and status.")
    retry_count = str(data.get("retryCount") or "")[:10]
    failure_reason = str(data.get("failureReason") or "")[:120]
    fingerprint = hashlib.sha256(f"{provider}|{message_id}|{status_raw}|{retry_count}|{failure_reason}".encode()).hexdigest()
    phone = "".join(ch for ch in str(data.get("phoneNumber") or "") if ch.isdigit())
    with transaction.atomic():
        report, created = SMSDeliveryReport.objects.get_or_create(
            fingerprint=fingerprint,
            defaults={
                "provider": provider,
                "provider_message_id": message_id,
                "status": status_raw[:40],
                "failure_reason": failure_reason,
                "network_code": str(data.get("networkCode") or "")[:20],
                "retry_count": retry_count,
                "phone_masked": f"{phone[:5]}***{phone[-3:]}" if len(phone) >= 7 else "",
            },
        )
        if not created:
            return report, "duplicate"
        sms = SMSLog.objects.select_for_update().filter(provider_message_id=message_id).first()
        report.sms = sms
        new_status = AT_REPORT_STATUS.get(status_raw.replace(" ", "").lower())
        if sms is None:
            report.note = "No outbox row has this message id."
        elif new_status is None:
            report.note = f"Unrecognised status {status_raw!r}; stored only."
        elif SMSLog.STATUS_RANK.get(new_status, 0) <= SMSLog.STATUS_RANK.get(sms.status, 0) and sms.status != SMSLog.STATUS_UNKNOWN:
            report.note = f"Older than current status {sms.status}; ignored."
        else:
            sms.status = new_status
            sms.provider_status = status_raw[:60]
            sms.last_report_at = timezone.now()
            fields = ["status", "provider_status", "last_report_at"]
            if new_status == SMSLog.STATUS_DELIVERED:
                sms.delivered_at = timezone.now()
                fields.append("delivered_at")
            if new_status == SMSLog.STATUS_FAILED:
                sms.failure_reason = failure_reason or status_raw[:120]
                fields.append("failure_reason")
            sms.save(update_fields=fields)
            report.applied = True
        report.save(update_fields=["sms", "note", "applied"])
    return report, "applied" if report.applied else "stored"
