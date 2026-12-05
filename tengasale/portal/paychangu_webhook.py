"""
PayChangu webhook processing.

Money rules enforced here (each one has a regression test in
portal/tests_paychangu_webhook_safety.py):

1. A webhook is only a hint. Credit is granted only after PayChangu's own
   verification API says SUCCESS for the same amount and currency.
2. When PAYCHANGU_WEBHOOK_SECRET is configured, an unsigned or wrongly signed
   webhook is rejected before anything else happens.
3. Mock verification (no PayChangu keys, or MOCK_PAYMENTS=true) never credits
   a customer unless PAYCHANGU_WEBHOOK_ALLOW_MOCK is explicitly enabled for a
   local/test environment. Production has no PayChangu keys, so without this
   rule any caller who knew a payment reference could credit it.
4. A failed or unreachable verification leaves the payment pending. It is never
   treated as success.
5. Marking the transaction paid and crediting the contract happen in one
   database transaction with both rows locked. A repeated or concurrent
   callback sees the paid status and stops; a crash rolls both back, and the
   provider's retry can complete the work.
"""
from __future__ import annotations

import json
import logging
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.db import transaction
from django.http import JsonResponse
from django.utils import timezone

from core.models import AuditLog

from .models import PaymentContract, PaymentTransaction

logger = logging.getLogger(__name__)

SIGNATURE_HEADERS = (
    "HTTP_SIGNATURE",
    "HTTP_X_SIGNATURE",
    "HTTP_X_PAYCHANGU_SIGNATURE",
)


def _signature_from(request) -> str:
    for header in SIGNATURE_HEADERS:
        value = request.META.get(header, "")
        if value:
            return value.strip()
    return ""


def _to_decimal(value) -> Decimal | None:
    if value in (None, ""):
        return None
    try:
        return Decimal(str(value).replace(",", "").strip())
    except (InvalidOperation, ValueError):
        return None


def mock_credit_allowed() -> bool:
    """Mock verification may credit only where explicitly allowed (local/test)."""
    return bool(getattr(settings, "PAYCHANGU_WEBHOOK_ALLOW_MOCK", False))


def _audit(request, detail: dict, object_id: str = ""):
    from .views import _portal_audit

    try:
        _portal_audit(AuditLog.ACTION_WEBHOOK, "PayChangu", object_id, detail, request)
    except Exception:  # auditing must never break webhook handling
        logger.exception("PayChangu webhook audit failed")


def handle_paychangu_webhook(request):
    from integrations import paychangu_client

    from .services import apply_payment_to_contract
    from .views import _maybe_activate_contract_after_deposit, _portal_audit, _send_payment_notifications

    if request.method != "POST":
        return JsonResponse({"ok": False}, status=405)

    raw_body = request.body
    signature = _signature_from(request)
    secret_configured = bool(str(getattr(settings, "PAYCHANGU_WEBHOOK_SECRET", "")).strip())

    # Rule 2: a configured secret is mandatory, not advisory.
    if secret_configured:
        if not signature or not paychangu_client.verify_webhook_signature(raw_body, signature):
            logger.warning("PayChangu webhook rejected: missing or invalid signature")
            _audit(request, {"event": "rejected_invalid_signature", "signature_present": bool(signature)})
            return JsonResponse({"ok": False, "message": "Invalid signature."}, status=401)

    try:
        data = json.loads(raw_body.decode("utf-8")) if raw_body else {}
    except Exception:
        logger.error("PayChangu webhook: invalid JSON body")
        return JsonResponse({"ok": True, "message": "Invalid JSON"}, status=200)
    if not isinstance(data, dict):
        return JsonResponse({"ok": True, "message": "Invalid JSON"}, status=200)

    tx_ref = str(
        data.get("tx_ref")
        or data.get("reference")
        or data.get("transaction_id")
        or data.get("payment_reference")
        or data.get("transaction_reference")
        or ""
    ).strip()
    event_type = str(data.get("event", "payment.webhook"))

    _audit(
        request,
        {
            "tx_ref": tx_ref,
            "event": event_type,
            "signature_checked": secret_configured,
            "keys": sorted(data.keys()),
        },
        tx_ref,
    )

    if not tx_ref:
        return JsonResponse({"ok": True}, status=200)

    tx = PaymentTransaction.objects.filter(internal_reference=tx_ref).select_related("payment_contract").first()
    if tx is None:
        logger.warning("PayChangu webhook: transaction not found for tx_ref=%s", tx_ref)
        return JsonResponse({"ok": True, "message": "Transaction not found"}, status=200)

    if tx.status == PaymentTransaction.STATUS_PAID:
        return JsonResponse({"ok": True, "message": "Already processed"}, status=200)

    # Rule 3: never let mock verification credit a real ledger.
    if paychangu_client.is_mock_mode() and not mock_credit_allowed():
        logger.error("PayChangu webhook ignored for %s: PayChangu is not configured (mock mode)", tx_ref)
        _audit(request, {"event": "ignored_mock_mode", "tx_ref": tx_ref}, tx_ref)
        return JsonResponse({"ok": False, "message": "Payment provider is not configured."}, status=503)

    # Rule 1 and 4: ask PayChangu. Network failure means "still pending".
    try:
        if tx.charge_id:
            verify_result = paychangu_client.momo_verify(tx.charge_id)
        else:
            verify_result = paychangu_client.verify_transaction(tx_ref)
    except Exception:
        logger.exception("PayChangu webhook: verification call failed for %s", tx_ref)
        verify_result = {"status": "ERROR"}
    verified_status = str(verify_result.get("status") or "PENDING").upper()

    if verified_status == "FAILED":
        with transaction.atomic():
            locked = PaymentTransaction.objects.select_for_update().get(pk=tx.pk)
            if locked.status != PaymentTransaction.STATUS_PAID:
                locked.status = PaymentTransaction.STATUS_FAILED
                locked.webhook_payload = data
                locked.raw_response = verify_result.get("raw_response", {}) or {}
                locked.save(update_fields=["status", "webhook_payload", "raw_response", "updated_at"])
        return JsonResponse({"ok": True}, status=200)

    if verified_status != "SUCCESS":
        PaymentTransaction.objects.filter(pk=tx.pk).exclude(status=PaymentTransaction.STATUS_PAID).update(
            webhook_payload=data, updated_at=timezone.now()
        )
        return JsonResponse({"ok": True, "message": "Payment not yet confirmed."}, status=200)

    # Rule 1: amount and currency must match what the customer was asked to pay.
    verified_amount = _to_decimal(verify_result.get("amount"))
    verified_currency = str(verify_result.get("currency") or tx.currency or "MWK").upper()
    mock_verified = paychangu_client.is_mock_mode()
    if not mock_verified and (verified_amount is None or verified_amount != tx.amount or verified_currency != (tx.currency or "MWK").upper()):
        logger.error(
            "PayChangu webhook: amount/currency mismatch for %s (expected %s %s, verified %s %s) — held for review",
            tx_ref, tx.amount, tx.currency, verified_amount, verified_currency,
        )
        PaymentTransaction.objects.filter(pk=tx.pk).update(
            webhook_payload=data,
            raw_response=verify_result.get("raw_response", {}) or {},
            updated_at=timezone.now(),
        )
        _audit(
            request,
            {
                "event": "held_amount_mismatch",
                "tx_ref": tx_ref,
                "expected_amount": str(tx.amount),
                "verified_amount": str(verified_amount),
                "verified_currency": verified_currency,
            },
            tx_ref,
        )
        return JsonResponse({"ok": True, "message": "Held for review."}, status=200)

    # Rule 5: one atomic, locked posting.
    try:
        with transaction.atomic():
            tx = PaymentTransaction.objects.select_for_update().get(pk=tx.pk)
            if tx.status == PaymentTransaction.STATUS_PAID:
                return JsonResponse({"ok": True, "message": "Already processed"}, status=200)
            contract = PaymentContract.objects.select_for_update().get(pk=tx.payment_contract_id)
            is_deposit = tx.payment_type == PaymentTransaction.TYPE_DEPOSIT

            tx.status = PaymentTransaction.STATUS_PAID
            tx.paid_at = timezone.now()
            tx.webhook_payload = data
            tx.raw_response = verify_result.get("raw_response", {}) or {}
            tx.balance_before = contract.deposit_remaining if is_deposit else contract.remaining_amount
            tx.save(update_fields=["status", "paid_at", "webhook_payload", "raw_response", "balance_before", "updated_at"])

            result = apply_payment_to_contract(contract, tx.amount, payment_type=tx.payment_type)

            tx.balance_after = contract.deposit_remaining if is_deposit else contract.remaining_amount
            tx.save(update_fields=["balance_after", "updated_at"])

            from .services import finalize_paid_transaction_commission

            finalize_paid_transaction_commission(tx)
    except Exception:
        logger.exception("PayChangu webhook: posting failed for %s; rolled back for retry", tx_ref)
        return JsonResponse({"ok": False, "message": "Temporary error; please retry."}, status=500)

    unapplied = tx.amount - Decimal(str(result.get("applied") or 0))
    if not is_deposit and unapplied > 0:
        # Overpayment or payment on a settled contract: money was received but
        # not credited. Surface it for reconciliation instead of losing it.
        logger.warning("PayChangu webhook: MWK %s of %s not applied (%s)", unapplied, tx_ref, result.get("error", "overpayment"))
        _audit(
            request,
            {"event": "unapplied_amount", "tx_ref": tx_ref, "unapplied": str(unapplied), "reason": result.get("error", "overpayment")},
            tx_ref,
        )

    _maybe_activate_contract_after_deposit(contract, tx)
    _send_payment_notifications(tx, contract)
    _portal_audit(
        AuditLog.ACTION_PAYMENT,
        "PaymentTransaction",
        tx.id,
        {
            "tx_ref": tx_ref,
            "contract": contract.contract_number,
            "amount": str(tx.amount),
            "payment_type": tx.payment_type,
            "status": "paid",
        },
        request,
    )
    return JsonResponse({"ok": True}, status=200)
