"""
Contract balance integrity.

1. The contracted daily instalment never changes after a repayment
   (previously it shrank to remaining / full term after every payment).
2. The confirmed deposit counts toward the contract total exactly once
   (previously customers owed their deposit twice).
3. restore_contracted_instalments only changes data with --apply, uses the
   signed agreement, and audits every change.
"""
from decimal import Decimal
from io import StringIO

import pytest
from django.core.management import call_command
from django.utils import timezone

from core.models import AuditLog
from portal.models import PaymentContract, PaymentTransaction, generate_contract_number
from portal.services import apply_payment_to_contract, calculate_remaining_amount

pytestmark = [pytest.mark.django_db, pytest.mark.money]


def _contract(**kw):
    data = dict(
        contract_number=generate_contract_number(), customer_name="Balance Test", customer_phone="0881000000",
        total_amount=Decimal("360000"), deposit_required=Decimal("36000"), deposit_paid=Decimal("0"),
        amount_paid=Decimal("0"), daily_price=Decimal("1000"), thirty_day_price=Decimal("30000"),
        term_months=12, status=PaymentContract.STATUS_ACTIVE,
    )
    data.update(kw)
    return PaymentContract.objects.create(**data)


def _confirm_deposit(contract, amount):
    PaymentTransaction.objects.create(
        payment_contract=contract, payment_type=PaymentTransaction.TYPE_DEPOSIT, amount=amount,
        phone="0881000000", status=PaymentTransaction.STATUS_PAID, paid_at=timezone.now(),
    )
    apply_payment_to_contract(contract, amount, payment_type=PaymentTransaction.TYPE_DEPOSIT)
    contract.refresh_from_db()


def test_instalment_stays_fixed_after_repayments():
    c = _contract(deposit_paid=Decimal("36000"))
    for _ in range(5):
        apply_payment_to_contract(c, Decimal("1000"))
        c.refresh_from_db()
    assert c.daily_price == Decimal("1000")
    assert c.thirty_day_price == Decimal("30000")


def test_paying_the_shown_instalment_every_day_finishes_on_time():
    """Previously: after 360 days only ~63% was collected and the contract never ended."""
    c = _contract(total_amount=Decimal("36000"), deposit_required=Decimal("0"), daily_price=Decimal("100"),
                  thirty_day_price=Decimal("3000"))
    days = 0
    while c.status != PaymentContract.STATUS_COMPLETED and days < 400:
        apply_payment_to_contract(c, c.daily_price)
        c.refresh_from_db()
        days += 1
    assert days == 360
    assert c.amount_paid == Decimal("36000")


def test_deposit_counts_toward_total_once():
    c = _contract()
    _confirm_deposit(c, Decimal("36000"))
    assert c.deposit_paid == Decimal("36000")
    assert calculate_remaining_amount(c) == Decimal("324000")  # was 360,000: deposit owed twice
    assert c.total_received == Decimal("36000")
    assert c.progress_percent == 10


def test_contract_completes_when_deposit_plus_repayments_reach_total():
    c = _contract()
    _confirm_deposit(c, Decimal("36000"))
    result = apply_payment_to_contract(c, Decimal("330000"))  # 6,000 more than owed
    c.refresh_from_db()
    assert result["applied"] == Decimal("324000")
    assert c.amount_paid == Decimal("324000")
    assert c.status == PaymentContract.STATUS_COMPLETED
    assert calculate_remaining_amount(c) == Decimal("0")


def test_unconfirmed_deposit_is_not_counted():
    c = _contract()
    PaymentTransaction.objects.create(payment_contract=c, payment_type=PaymentTransaction.TYPE_DEPOSIT,
                                      amount=Decimal("36000"), phone="0881000000",
                                      status=PaymentTransaction.STATUS_PENDING)
    assert calculate_remaining_amount(c) == Decimal("360000")


# ── restore_contracted_instalments ───────────────────────────────────────────

@pytest.fixture
def drifted():
    from applications.models import FinancingApplication
    from contracts.models import Contract

    from django.contrib.auth import get_user_model

    merchant = get_user_model().objects.create_user(username="drift-merchant", password="x-12345678")
    app = FinancingApplication.objects.create(customer_name="Drift", national_id="DRIFT001", status="approved", created_by=merchant)
    Contract.objects.create(application=app, merchant=merchant, customer_name="Drift",
                            daily_payment=Decimal("1000"), monthly_payment=Decimal("30000"))
    return _contract(source_application=app, daily_price=Decimal("367"), thirty_day_price=Decimal("11000"))


def test_restore_command_is_dry_run_by_default(drifted):
    out = StringIO()
    call_command("restore_contracted_instalments", stdout=out)
    drifted.refresh_from_db()
    assert drifted.daily_price == Decimal("367")
    assert "daily 367.00 -> 1000.00" in out.getvalue()
    assert "Dry run: 1 drifted" in out.getvalue()


def test_restore_command_applies_signed_terms_and_audits(drifted):
    unlinked = _contract(daily_price=Decimal("200"))
    call_command("restore_contracted_instalments", "--apply", stdout=StringIO())
    drifted.refresh_from_db()
    unlinked.refresh_from_db()
    assert (drifted.daily_price, drifted.thirty_day_price) == (Decimal("1000"), Decimal("30000"))
    assert unlinked.daily_price == Decimal("200")  # no signed agreement: never invented
    log = AuditLog.objects.get(detail__event="contracted_instalment_restored")
    assert log.detail["before"]["daily_price"] == "367.00"
