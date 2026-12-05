"""
HQ device and recovery actions must not misstate money or device state.

1. "Release device" is refused unless the contract is completed and paid off
   (previously any contract could be released by a forged POST), and it never
   claims the device is unlocked: only the lock provider can confirm that.
2. Recording a resale never adds resale proceeds to the customer's amount_paid
   (previously it did, making the customer look like they had paid).
"""
from decimal import Decimal

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse

from accounts.utils import assign_role
from core.models import AuditLog
from portal.models import PaymentContract, generate_contract_number

pytestmark = [pytest.mark.django_db, pytest.mark.money]


@pytest.fixture
def hq_client(client):
    user = get_user_model().objects.create_user(username="hq-device-test", password="x-12345678")
    assign_role(user, "hq")
    client.force_login(user)
    return client


def _contract(**kw):
    data = dict(
        contract_number=generate_contract_number(), customer_name="Device Test", customer_phone="0881000001",
        total_amount=Decimal("100000"), deposit_required=Decimal("0"), deposit_paid=Decimal("0"),
        amount_paid=Decimal("40000"), daily_price=Decimal("300"), thirty_day_price=Decimal("9000"),
        status=PaymentContract.STATUS_ACTIVE,
        device_enrollment_status=PaymentContract.ENROLLMENT_ENROLLED,
        device_lock_status=PaymentContract.LOCK_STATUS_LOCKED,
    )
    data.update(kw)
    return PaymentContract.objects.create(**data)


def test_release_refused_for_unpaid_contract(hq_client):
    c = _contract()
    resp = hq_client.post(reverse("hq_devices"), {"action": "release_device", "contract_id": c.pk})
    assert resp.status_code == 200
    c.refresh_from_db()
    assert c.device_enrollment_status == PaymentContract.ENROLLMENT_ENROLLED
    assert c.device_lock_status == PaymentContract.LOCK_STATUS_LOCKED
    assert AuditLog.objects.filter(action="hq_device_release_refused", object_id=str(c.pk)).exists()
    assert b"not paid off" in resp.content


def test_release_refused_when_marked_completed_but_balance_remains(hq_client):
    c = _contract(status=PaymentContract.STATUS_COMPLETED)
    hq_client.post(reverse("hq_devices"), {"action": "release_device", "contract_id": c.pk})
    c.refresh_from_db()
    assert c.device_enrollment_status == PaymentContract.ENROLLMENT_ENROLLED


def test_release_of_paid_off_contract_does_not_claim_unlock(hq_client):
    c = _contract(status=PaymentContract.STATUS_COMPLETED, amount_paid=Decimal("100000"))
    resp = hq_client.post(reverse("hq_devices"), {"action": "release_device", "contract_id": c.pk})
    c.refresh_from_db()
    assert c.device_enrollment_status == PaymentContract.ENROLLMENT_NONE
    assert c.device_lock_status == PaymentContract.LOCK_STATUS_LOCKED  # unchanged until the provider confirms
    log = AuditLog.objects.get(action="hq_device_release", object_id=str(c.pk))
    assert log.detail["provider_command_sent"] is False
    assert b"Release the lock in the device provider" in resp.content


def test_resale_does_not_inflate_customer_payments(hq_client):
    c = _contract(status=PaymentContract.STATUS_READY_FOR_RESALE)
    hq_client.post(reverse("hq_repossession_resale"),
                   {"action": "record_resale", "contract_id": c.pk, "resale_amount": "55000"})
    c.refresh_from_db()
    assert c.status == PaymentContract.STATUS_RESOLD
    assert c.amount_paid == Decimal("40000")
    log = AuditLog.objects.get(action="hq_recovery_record_resale", object_id=str(c.pk))
    assert log.detail["resale_amount"] == "55000"


def test_resale_with_invalid_amount_changes_nothing(hq_client):
    c = _contract(status=PaymentContract.STATUS_READY_FOR_RESALE)
    resp = hq_client.post(reverse("hq_repossession_resale"),
                          {"action": "record_resale", "contract_id": c.pk, "resale_amount": "abc"})
    assert resp.status_code == 200
    c.refresh_from_db()
    assert c.status == PaymentContract.STATUS_READY_FOR_RESALE
