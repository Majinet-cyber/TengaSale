"""Money out for stock, and contracts Upya does not have. Money in always comes from Upya."""
from datetime import timedelta
from decimal import Decimal

import pytest
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.urls import reverse
from django.utils import timezone

from accounts.utils import assign_role
from applications.models import FinancingApplication
from commissions.models import MerchantContractPayout
from core.models import AuditLog
from dashboard import cash_views
from dashboard.models import CashCount, CashOut
from dashboard.systems import systems
from portal.models import PaymentContract
from portal.retire import CannotRetire, put_back, retire
from upya_sync.models import UpyaContract, UpyaPayment, UpyaSyncRun

pytestmark = pytest.mark.django_db
TODAY = timezone.localdate


@pytest.fixture(autouse=True)
def clean():
    cache.clear()


@pytest.fixture
def hq(client):
    user = get_user_model().objects.create_user(username="cash-hq", password="test-pass-123", is_superuser=True, is_staff=True)
    assign_role(user, "hq")
    client.force_login(user)
    return user


def sold(n=1, owed=500, **kw):
    return UpyaContract.objects.create(contract_number=f"A2000000{n}", review="real", status="ENABLED", onboarding_status="Signed",
                                       client_name="Synthetic Buyer", product_name="Phone X", remaining_debt=owed,
                                       signing_date=timezone.now(), **kw)


def pay(c, amount, days=0, **kw):
    return UpyaPayment.objects.create(**{"fingerprint": f"c{UpyaPayment.objects.count()}", "contract": c, "status": "ACCEPTED", "amount": amount,
                                         "contract_number": c.contract_number if c else "", "paid_at": timezone.now() - timedelta(days=days), **kw})


def out(amount, days=0, **kw):
    return CashOut.objects.create(taken_on=TODAY() - timedelta(days=days), amount=amount, **kw)


def test_the_verdict_never_guesses_and_follows_the_money():
    assert cash_views.verdict()["title"] == "Not known yet"
    c = sold(owed=300)
    pay(c, 1000, days=10)  # before the first withdrawal, so not counted against it
    out(500, days=3)
    assert (cash_views.verdict()["title"], cash_views.verdict()["gap"]) == ("Losing", Decimal("-500"))
    pay(c, 250, days=1)
    assert cash_views.verdict()["title"] == "Not back yet"
    pay(c, 250)
    assert cash_views.verdict()["title"] == "Progressing"


def test_the_account_is_worked_out_from_the_last_count():
    assert cash_views.account() is None
    c = sold()
    CashCount.objects.create(day=TODAY() - timedelta(days=5), balance=1000)
    pay(c, 400, days=3)
    out(150, days=2, returned=50)
    assert cash_views.account()["expected"] == 1300
    CashCount.objects.create(day=TODAY() - timedelta(days=1), balance=1280)
    result = cash_views.account()
    assert (result["should"], result["difference"], result["expected"]) == (1300, -20, 1280)


def test_recording_stock_reconciles_it_and_counts_phones(client, hq):
    sold()
    url = reverse("hq_stock_cash")
    form = {"amount": "1,000,000", "purpose": "stock", "day": str(TODAY()), "supplier": "Synthetic Supplier",
            "phone": ["Phone X", ""], "quantity": ["4", ""], "unit_cost": ["200,000", ""]}
    page = client.post(url, form, follow=True)
    row = CashOut.objects.get()
    assert row.unexplained == 200000 and "200,000 not explained" in page.content.decode()
    detail = reverse("hq_stock_cash_out", args=[row.pk])
    client.post(detail, {"action": "returned", "returned": "200001"})
    assert CashOut.objects.get().returned == 0
    client.post(detail, {"action": "returned", "returned": "200000"})
    assert CashOut.objects.get().unexplained == 0
    html = client.get(url).content.decode()
    assert "Reconciled" in html and "3 should be left" in html
    client.post(detail, {"action": "cancel", "reason": ""})
    assert CashOut.objects.get().cancelled_at is None
    client.post(detail, {"action": "cancel", "reason": "Typed twice"})
    assert cash_views.verdict()["title"] == "Not known yet" and CashOut.objects.count() == 1
    assert set(AuditLog.objects.values_list("action", flat=True)) >= {"cash_out_recorded", "cash_returned", "cash_out_cancelled"}


@pytest.mark.parametrize("change", [
    {"amount": "0"}, {"amount": "-5"}, {"amount": "NaN"}, {"amount": "lots"}, {"purpose": "gift"}, {"day": "2999-01-01"}, {"day": "x"},
    {"phone": "Phone X", "quantity": "0", "unit_cost": "5"}, {"phone": "Phone X", "quantity": "2", "unit_cost": "900"}])
def test_bad_entries_save_nothing(client, hq, change):
    form = {"amount": "1000", "purpose": "stock", "day": str(TODAY()), **change}
    assert client.post(reverse("hq_stock_cash"), form).status_code == 200
    assert not CashOut.objects.exists()


def test_only_hq_sees_it(client):
    user = get_user_model().objects.create_user(username="cash-merchant", password="test-pass-123")
    assign_role(user, "merchant")
    client.force_login(user)
    assert client.get(reverse("hq_stock_cash")).status_code in (302, 403)


def test_payments_work_when_upya_shows_money_arriving():
    can = {m: True for m in ("operations", "devices", "payments", "underwriting")}
    UpyaSyncRun.objects.create(mode="full", status=UpyaSyncRun.STATUS_SUCCESS, finished_at=timezone.now())
    c = sold()
    rows = {r["key"]: r for r in systems(can)}
    assert (rows["payments"]["level"], rows["locking"]["label"], rows["locking"]["words"]) == ("warn", "PayTrigger", "Not connected")
    pay(c, 18000)
    assert {r["key"]: r for r in systems(can)}["payments"]["words"] == "Working"


def test_overview_shows_green_amounts_names_and_beam(client, hq):
    UpyaSyncRun.objects.create(mode="full", status=UpyaSyncRun.STATUS_SUCCESS, finished_at=timezone.now())
    c = sold()
    pay(c, 18000)
    pay(None, 700, status="UNASSIGNED")
    response = client.get(reverse("hq_dashboard"))
    html = response.content.decode()
    assert "+18,000" in html and "Synthetic Buyer" in html and reverse("upya_contract", args=[c.contract_number]) in html
    assert 'data-testid="rail-beam"' in html and 'data-testid="nav-beam"' in html
    assert response.context["glance"]["to_reconcile"] == 1
    listed = client.get(reverse("hq_payment_collections") + "?period=year&show=other")
    assert "Not on a contract" in listed.content.decode()


def local(number="TS-MW-00000001", **kw):
    user = get_user_model().objects.create_user(username=f"shop-{number}", password="test-pass-123")
    app = FinancingApplication.objects.create(created_by=user, customer_name="Synthetic Buyer", status="contract_complete")
    c = PaymentContract.objects.create(contract_number=number, source_application=app, customer_name="Synthetic Buyer", customer_phone="0990000000",
                                       total_amount=1000, **{"status": "pending_activation", **kw})
    MerchantContractPayout.objects.create(merchant=user, contract=c, cash_price=900, total_payable=900)
    return c


def test_a_contract_upya_does_not_have_is_hidden_and_can_come_back(client, hq):
    c = local()
    with pytest.raises(CannotRetire):
        retire(c, hq)  # nothing copied from Upya yet: absence proves nothing
    sold()
    page = client.post(reverse("upya_not_in_upya"), {"contract": c.pk}, follow=True).content.decode()
    assert "out of Tenga" in page and 'data-testid="taken-out"' in page
    assert not PaymentContract.objects.exists() and PaymentContract.everything.count() == 1
    payout = MerchantContractPayout.objects.get()
    assert (payout.status, payout.contract_id, FinancingApplication.objects.get().status) == ("held", c.pk, "cancelled")
    client.post(reverse("upya_not_in_upya"), {"contract": c.pk, "action": "put_back"})
    assert PaymentContract.objects.get().archived_at is None
    assert (MerchantContractPayout.objects.get().status, FinancingApplication.objects.get().status) == ("pending", "contract_complete")
    assert AuditLog.objects.filter(action__in=["contract_not_in_upya_removed", "contract_put_back"]).count() == 2


def test_paid_active_or_matching_contracts_are_never_removed(hq):
    sold(payg_number="E1234567")
    for n, kw in enumerate([{"amount_paid": 5}, {"deposit_paid": 5}, {"status": "active"}, {"payg_number": "E1234567"}], start=2):
        c = local(f"TS-MW-0000000{n}", **kw)
        with pytest.raises(CannotRetire):
            retire(c, hq)
    assert PaymentContract.objects.count() == 4
    put_back(c, hq)  # nothing to do, and no error
