"""Contracts, phones and the report come only from Upya; tests and unsigned contracts never inflate them."""
from datetime import timedelta
from decimal import Decimal

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone

from upya_sync import registers
from upya_sync.models import UpyaAsset, UpyaContract, UpyaPayment, UpyaRecord, UpyaSchedule

pytestmark = pytest.mark.django_db


def make(n, **kw):
    values = {"status": "ENABLED", "onboarding_status": "Signed", "review": "real", "client_name": f"Customer {n}", "product_name": "Phone X",
              "total_cost": 1000, "total_paid": 200, "remaining_debt": 800, "signing_date": timezone.now() - timedelta(days=n), **kw}
    return UpyaContract.objects.create(contract_number=f"A0000000{n}", **values)


def due(number, days_ago, amount, missing, **kw):
    return UpyaSchedule.objects.create(upya_id=f"{number}-{days_ago}", contract_number=number, amount=amount, missing_amount=missing,
                                       due_at=timezone.now() - timedelta(days=days_ago), **kw)


@pytest.fixture
def hq(client):
    client.force_login(get_user_model().objects.create_superuser("reg-admin", "r@example.invalid", "test-pass-123"))
    session = client.session
    session["tenga_mfa_ok"] = True
    session.save()
    return client


def test_lateness_uses_only_passed_missing_dates():
    make(1)
    due("A00000001", 40, 100, 0)
    due("A00000001", 10, 100, 60)
    due("A00000001", -20, 100, 100)
    due("A00000001", 5, 100, 100, cancelled=True)
    assert registers.arrears()["A00000001"] == {"missing": Decimal("60"), "days": 10, "dates": 3}


def test_unknown_lateness_is_its_own_line():
    for n in (1, 2, 3):
        make(n)
    due("A00000001", 45, 100, 100)
    due("A00000002", -5, 100, 100)
    q = registers.credit_quality()
    assert [r["contracts"] for r in q["rows"]] == [1, 0, 1, 0, 1] and q["total"] == 2400 and q["missing"] == 100


def test_contract_lists_and_search(hq):
    make(1)
    make(2, review="test")
    make(3, status="LOCKED", onboarding_status="Approved")
    UpyaAsset.objects.create(serial_number="350000000000017", contract_number="A00000001", status="DEPLOYED")
    url = reverse("hq_portfolio")
    page = hq.get(url).content.decode()
    assert "Customer 1" in page and "Customer 2" not in page and "Customer 3" not in page
    assert "Customer 2" in hq.get(url, {"show": "test"}).content.decode()
    waiting = hq.get(url, {"show": "unsigned"}).content.decode()
    assert "Customer 3" in waiting and "Approved, not signed" in waiting
    assert "Customer 3" not in hq.get(url, {"show": "locked"}).content.decode()
    assert "Customer 1" in hq.get(url, {"q": "350000000000017"}).content.decode()
    sheet = hq.get(reverse("hq_portfolio_export_csv")).content.decode()
    assert "A00000001" in sheet and "A00000002" not in sheet


def test_one_contract_shows_its_money_and_what_is_not_counted(hq):
    c = make(1)
    UpyaPayment.objects.create(fingerprint="a", contract=c, contract_number=c.contract_number, amount=200, status="ACCEPTED", paid_at=timezone.now())
    UpyaPayment.objects.create(fingerprint="b", contract=c, contract_number=c.contract_number, amount=50, status="UNASSIGNED", paid_at=timezone.now())
    page = hq.get(reverse("upya_contract", args=[c.contract_number])).content.decode()
    assert "Unassigned, not counted" in page and "no due dates for this contract" in page
    assert hq.get(reverse("upya_contract", args=["A99999999"])).status_code == 404


def test_devices_come_from_upya_and_never_offer_enrolment(hq):
    make(1)
    make(2, review="test")
    UpyaRecord.objects.create(kind="products", number="P1", name="Tecno Pop 20")
    for i, (status, number) in enumerate([("DEPLOYED", "A00000001"), ("DEPLOYED", "A00000002"), ("INSTOCK", "")]):
        UpyaAsset.objects.create(serial_number=f"35000000000002{i}", status=status, contract_number=number, raw={"product": {"productReference": "P1"}})
    r = hq.get(reverse("hq_devices"))
    page = r.content.decode()
    assert r.context["count"] == {"customer": 1, "stock": 1, "locked": 0, "test": 1}
    assert "Tecno Pop 20" in page and "Enroll" not in page and "Not connected" in page
    assert reverse("hq_beam") in page


def test_report_names_nobody(hq):
    make(1)
    page = hq.get(reverse("hq_portfolio_investor_report")).content.decode()
    assert "No due dates in Upya" in page and "Customer 1" not in page


def test_spreadsheet_cells_cannot_run_formulas():
    assert registers._safe("=1+1") == "'=1+1" and registers._safe(-5) == "-5"


def test_paytrigger_page_is_honest(hq, client):
    url = reverse("hq_paytrigger")
    assert "Not connected" in hq.get(url).content.decode()
    hook = [s for s in [hq.get(url).context["callback"]]][0]
    path = "/" + hook.split("/", 1)[1]
    client.post(path, {}, content_type="application/json")
    assert hq.get(url).context["state"]["heard"] is None  # an empty call proves nothing
    client.post(path, {"imei": "x"}, content_type="application/json", HTTP_X_SIGN="secret-value")
    page = hq.get(url).content.decode()
    assert "X-Sign" in page and "secret-value" not in page


def test_live_server_never_simulates_a_lock(monkeypatch):
    from services.device_lock.registry import clear_provider_cache, get_lock_provider

    monkeypatch.setenv("RENDER", "true")
    clear_provider_cache()
    assert get_lock_provider("mock").lock_device(None)["success"] is False
    clear_provider_cache()
