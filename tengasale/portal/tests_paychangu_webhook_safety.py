"""
Regression tests for PayChangu webhook money safety.

Every test here describes a way a customer could previously be credited for
money Tenga never received, or credited twice. No network calls are made:
PayChangu verification is patched.
"""
import hashlib
import hmac
import json
from decimal import Decimal
from unittest.mock import patch

import pytest
from django.test import Client, override_settings
from django.utils import timezone

from core.models import AuditLog
from portal.models import PaymentContract, PaymentTransaction, generate_contract_number, generate_payg_number

pytestmark = [pytest.mark.django_db, pytest.mark.money, pytest.mark.security]

URL = "/pay/webhooks/paychangu/"
SECRET = "whsec-test-only"


@pytest.fixture
def contract():
    contract = PaymentContract.objects.create(
        contract_number=generate_contract_number(),
        payg_number=generate_payg_number(),
        customer_name="Webhook Customer",
        customer_phone="0881234567",
        total_amount=Decimal("150000"),
        deposit_required=Decimal("15000"),
        deposit_paid=Decimal("15000"),
        amount_paid=Decimal("15000"),
        daily_price=Decimal("1000"),
        term_months=5,
        status=PaymentContract.STATUS_ACTIVE,
    )
    # The fixture describes a confirmed deposit; balances read it from the ledger,
    # never from the deposit_paid snapshot (portal.services.contract_total_received).
    PaymentTransaction.objects.create(
        payment_contract=contract,
        provider=PaymentTransaction.PROVIDER_PAYCHANGU,
        payment_type=PaymentTransaction.TYPE_DEPOSIT,
        amount=Decimal("15000"),
        phone="0881234567",
        status=PaymentTransaction.STATUS_PAID,
        paid_at=timezone.now(),
    )
    return contract


@pytest.fixture
def pending_tx(contract):
    return PaymentTransaction.objects.create(
        payment_contract=contract,
        provider=PaymentTransaction.PROVIDER_PAYCHANGU,
        payment_type=PaymentTransaction.TYPE_REPAYMENT,
        amount=Decimal("5000"),
        phone="0881234567",
        status=PaymentTransaction.STATUS_PROCESSING,
    )


def _post(body: dict, signature: str | None = None):
    raw = json.dumps(body).encode()
    extra = {"HTTP_SIGNATURE": signature} if signature is not None else {}
    return Client().post(URL, data=raw, content_type="application/json", **extra)


def _sign(body: dict) -> str:
    return hmac.new(SECRET.encode(), json.dumps(body).encode(), hashlib.sha256).hexdigest()


def _success(amount="5000", currency="MWK"):
    return {"status": "SUCCESS", "amount": amount, "currency": currency, "raw_response": {}}


@pytest.fixture
def live_provider():
    """PayChangu behaves as a configured, non-mock provider."""
    with patch("integrations.paychangu_client.is_mock_mode", return_value=False):
        yield


# ── Rule 3: mock verification must not credit ─────────────────────────────────

@override_settings(PAYCHANGU_WEBHOOK_SECRET="", PAYCHANGU_WEBHOOK_ALLOW_MOCK=False, MOCK_PAYMENTS=True)
def test_unconfigured_provider_cannot_credit_a_known_reference(pending_tx, contract):
    """Before the fix, any POST with a valid tx_ref was credited when PayChangu had no keys."""
    response = _post({"tx_ref": pending_tx.internal_reference, "event": "payment.success"})

    assert response.status_code == 503
    pending_tx.refresh_from_db()
    contract.refresh_from_db()
    assert pending_tx.status == PaymentTransaction.STATUS_PROCESSING
    assert contract.amount_paid == Decimal("15000")


def test_production_settings_hard_disable_mock_credit():
    import importlib
    import os

    os.environ.setdefault("DJANGO_SECRET_KEY", "test-only")
    with patch.dict(os.environ, {"PAYCHANGU_WEBHOOK_ALLOW_MOCK": "true", "DJANGO_SECRET_KEY": "x", "SECRET_KEY": "x"}):
        prod = importlib.import_module("config.settings_production")
        prod = importlib.reload(prod)
    assert prod.PAYCHANGU_WEBHOOK_ALLOW_MOCK is False


# ── Rule 2: signature is mandatory when a secret is configured ────────────────

@override_settings(PAYCHANGU_WEBHOOK_SECRET=SECRET)
@pytest.mark.parametrize("signature", [None, "", "not-the-signature"])
def test_bad_or_missing_signature_is_rejected_before_verification(pending_tx, contract, live_provider, signature):
    body = {"tx_ref": pending_tx.internal_reference, "event": "payment.success"}
    with patch("integrations.paychangu_client.verify_transaction") as verify:
        response = _post(body, signature)

    assert response.status_code == 401
    verify.assert_not_called()
    pending_tx.refresh_from_db()
    assert pending_tx.status == PaymentTransaction.STATUS_PROCESSING
    assert AuditLog.objects.filter(detail__event="rejected_invalid_signature").exists()


@override_settings(PAYCHANGU_WEBHOOK_SECRET=SECRET)
def test_correctly_signed_and_verified_webhook_credits_once(pending_tx, contract, live_provider):
    body = {"tx_ref": pending_tx.internal_reference, "event": "payment.success"}
    with patch("integrations.paychangu_client.verify_transaction", return_value=_success()):
        response = _post(body, _sign(body))

    assert response.status_code == 200
    pending_tx.refresh_from_db()
    contract.refresh_from_db()
    assert pending_tx.status == PaymentTransaction.STATUS_PAID
    # 150,000 total − (15,000 confirmed deposit + 15,000 repayments) = 120,000
    assert pending_tx.balance_before == Decimal("120000")
    assert pending_tx.balance_after == Decimal("115000")
    assert contract.amount_paid == Decimal("20000")


# ── Rule 4: failed verification is never success ─────────────────────────────

@override_settings(PAYCHANGU_WEBHOOK_SECRET="")
def test_verification_outage_does_not_fall_back_to_webhook_event(pending_tx, contract, live_provider):
    """Before the fix, an exception in verify fell back to trusting event='success'."""
    with patch("integrations.paychangu_client.verify_transaction", side_effect=TimeoutError("down")):
        response = _post({"tx_ref": pending_tx.internal_reference, "event": "payment.success"})

    assert response.status_code == 200
    pending_tx.refresh_from_db()
    contract.refresh_from_db()
    assert pending_tx.status == PaymentTransaction.STATUS_PROCESSING
    assert contract.amount_paid == Decimal("15000")


@override_settings(PAYCHANGU_WEBHOOK_SECRET="")
def test_failed_verification_marks_failed_without_credit(pending_tx, contract, live_provider):
    with patch("integrations.paychangu_client.verify_transaction", return_value={"status": "FAILED", "raw_response": {}}):
        _post({"tx_ref": pending_tx.internal_reference})

    pending_tx.refresh_from_db()
    contract.refresh_from_db()
    assert pending_tx.status == PaymentTransaction.STATUS_FAILED
    assert contract.amount_paid == Decimal("15000")


# ── Rule 1: amount and currency must match ────────────────────────────────────

@override_settings(PAYCHANGU_WEBHOOK_SECRET="")
@pytest.mark.parametrize("amount,currency", [("50", "MWK"), (None, "MWK"), ("5000", "USD")])
def test_mismatched_verified_amount_is_held_not_credited(pending_tx, contract, live_provider, amount, currency):
    with patch("integrations.paychangu_client.verify_transaction", return_value=_success(amount, currency)):
        response = _post({"tx_ref": pending_tx.internal_reference})

    assert response.json()["message"] == "Held for review."
    pending_tx.refresh_from_db()
    contract.refresh_from_db()
    assert pending_tx.status == PaymentTransaction.STATUS_PROCESSING
    assert contract.amount_paid == Decimal("15000")
    assert AuditLog.objects.filter(detail__event="held_amount_mismatch").exists()


# ── Rule 5: idempotency and atomicity ─────────────────────────────────────────

@override_settings(PAYCHANGU_WEBHOOK_SECRET="")
def test_repeated_callbacks_credit_exactly_once(pending_tx, contract, live_provider):
    with patch("integrations.paychangu_client.verify_transaction", return_value=_success()):
        for _ in range(3):
            _post({"tx_ref": pending_tx.internal_reference})

    contract.refresh_from_db()
    assert contract.amount_paid == Decimal("20000")
    assert PaymentTransaction.objects.filter(
        payment_contract=contract, status=PaymentTransaction.STATUS_PAID,
    ).exclude(payment_type=PaymentTransaction.TYPE_DEPOSIT).count() == 1


@override_settings(PAYCHANGU_WEBHOOK_SECRET="")
def test_crash_while_crediting_rolls_back_paid_status(pending_tx, contract, live_provider):
    """Before the fix, the tx stayed PAID while the contract was never credited."""
    with patch("integrations.paychangu_client.verify_transaction", return_value=_success()), \
         patch("portal.services.apply_payment_to_contract", side_effect=RuntimeError("db hiccup")):
        response = _post({"tx_ref": pending_tx.internal_reference})

    assert response.status_code == 500  # provider will retry
    pending_tx.refresh_from_db()
    contract.refresh_from_db()
    assert pending_tx.status == PaymentTransaction.STATUS_PROCESSING
    assert contract.amount_paid == Decimal("15000")

    # The retry then succeeds and credits exactly once.
    with patch("integrations.paychangu_client.verify_transaction", return_value=_success()):
        assert _post({"tx_ref": pending_tx.internal_reference}).status_code == 200
    contract.refresh_from_db()
    assert contract.amount_paid == Decimal("20000")


@override_settings(PAYCHANGU_WEBHOOK_SECRET="")
def test_overpayment_is_recorded_and_surfaced_not_silently_lost(contract, live_provider):
    contract.amount_paid = Decimal("133000")  # + 15,000 deposit: 2,000 left to pay
    contract.save(update_fields=["amount_paid"])
    tx = PaymentTransaction.objects.create(
        payment_contract=contract,
        provider=PaymentTransaction.PROVIDER_PAYCHANGU,
        amount=Decimal("5000"),
        phone="0881234567",
        status=PaymentTransaction.STATUS_PROCESSING,
    )
    with patch("integrations.paychangu_client.verify_transaction", return_value=_success()):
        _post({"tx_ref": tx.internal_reference})

    tx.refresh_from_db()
    contract.refresh_from_db()
    assert tx.status == PaymentTransaction.STATUS_PAID  # money really arrived
    assert contract.amount_paid == Decimal("135000")  # only the 2,000 balance is applied
    assert contract.remaining_amount == Decimal("0")
    assert contract.status == PaymentContract.STATUS_COMPLETED
    event = AuditLog.objects.get(detail__event="unapplied_amount")
    assert Decimal(event.detail["unapplied"]) == Decimal("3000")
