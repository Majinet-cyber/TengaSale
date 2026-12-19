"""Only real contracts count, full copies notice deletions, and history is never invented. Synthetic records only."""
from datetime import datetime, timedelta, timezone as tz
from decimal import Decimal

import pytest
from django.contrib.auth import get_user_model
from django.test import Client, override_settings
from django.urls import reverse
from django.utils import timezone

from core.models import AuditLog
from upya_sync import background, reporting, services
from upya_sync.models import PortfolioSnapshot, UpyaContract, UpyaPayment, UpyaRecord, UpyaSchedule, UpyaSyncRun
from upya_sync.tests import UPYA, FakeUpya, client_for, contract, payment

pytestmark = pytest.mark.django_db


def pay(key, number, amount, when, status="ACCEPTED", deposit=False):
    services.upsert_payment({**payment(key, number, amount, status, when.isoformat()), "isDownPayment": deposit})


def test_test_and_unreviewed_contracts_count_nowhere():
    for n in (1, 2, 3):
        services.upsert_contract(contract(n, total=1000, paid=100))
        pay(n, f"A{n:08d}", 100, timezone.now())
    assert reporting.portfolio_now()["outstanding"] == 0 and reporting.coverage()["waiting"] == 3
    UpyaContract.objects.filter(contract_number="A00000001").update(review="real")
    UpyaContract.objects.filter(contract_number="A00000002").update(review="test")
    now = reporting.portfolio_now()
    assert (now["outstanding"], now["open_contracts"], now["collected"]) == (Decimal("900"), 1, Decimal("100"))
    assert not reporting.coverage()["complete"]


def test_a_sync_never_undoes_a_review():
    services.upsert_contract(contract(1))
    UpyaContract.objects.update(review="test")
    services.upsert_contract(contract(1, paid=999))
    c = UpyaContract.objects.get()
    assert (c.review, c.total_paid) == ("test", Decimal("999"))


@override_settings(**UPYA)
def test_full_copy_twice_gives_the_same_totals_and_all_lists():
    fake = FakeUpya({
        "contracts": [contract(1)], "assets": [], "payments": [payment(1, "A00000001")],
        "clients": [{"clientNumber": "C1", "profile": {"firstName": "Syn", "lastName": "Thetic"}, "idNumber": "SECRET-ID",
                     "contact": {"mobile": "991000001"}}],
        "products": [{"productReference": "P-1", "name": "Phone"}], "agents": [{"agentNumber": "AG1"}],
        "schedules": [{"_id": "s1", "rank": 1, "date": "2026-12-01T00:00:00Z", "amount": 10, "paid": False, "late": True,
                       "missingAmount": 10, "contract": {"contractNumber": "A00000001"}}]})
    totals = []
    for _ in range(2):
        run = services.run_sync(full=True, client=client_for(fake))
        UpyaContract.objects.update(review="real")
        totals.append((reporting.portfolio_now(), UpyaRecord.objects.count(), UpyaSchedule.objects.count()))
    assert totals[0] == totals[1] and totals[0][1:] == (3, 1)
    assert run.status == "success" and run.counts["schedules"]["upya_total"] == 1
    assert "SECRET-ID" not in str(UpyaRecord.objects.get(kind="clients").details)
    assert UpyaSchedule.objects.get().contract_number == "A00000001"


@override_settings(**UPYA)
def test_records_gone_from_upya_stop_counting_but_are_kept():
    fake = FakeUpya({"contracts": [contract(1), contract(2)], "assets": [], "payments": []})
    services.run_sync(full=True, client=client_for(fake))
    UpyaContract.objects.update(review="real")
    fake.data["contracts"] = [contract(1)]
    services.run_sync(full=True, client=client_for(fake))
    assert UpyaContract.objects.count() == 2 and reporting.contracts().count() == 1
    fake.data["contracts"] = []  # an empty answer is not proof that everything was deleted
    services.run_sync(full=True, client=client_for(fake))
    assert reporting.contracts().count() == 1


@override_settings(**UPYA)
def test_refused_supporting_list_is_reported_without_failing_the_copy():
    fake = FakeUpya({"contracts": [contract(1)], "assets": [], "payments": []}, fail={"agents": [403]})
    run = services.run_sync(full=True, client=client_for(fake))
    assert run.status == "success" and "permission" in run.counts["agents"]["error"]


def test_day_is_the_malawi_day_of_the_payment_not_of_the_copy():
    services.upsert_contract(contract(1))
    UpyaContract.objects.update(review="real")
    pay(1, "A00000001", 70, datetime(2026, 12, 9, 22, 30, tzinfo=tz.utc))  # 00:30 on the 10th in Malawi
    pay(2, "A00000001", 30, datetime(2026, 12, 9, 21, 30, tzinfo=tz.utc), deposit=True)  # 23:30 on the 9th
    at = datetime(2026, 12, 10, 22, 0, tzinfo=tz.utc) - timedelta(seconds=1)
    start = reporting.day_start(timezone.localdate(at))
    assert reporting.collected_between(start, start + timedelta(days=1))["total"] == 70
    before = reporting.collected_between(start - timedelta(days=1), start)
    assert (before["total"], before["deposits"]) == (30, 30)


def test_snapshots_start_only_with_real_contracts_and_change_needs_history():
    assert reporting.take_snapshot() is None and not PortfolioSnapshot.objects.exists()
    services.upsert_contract(contract(1, total=1000, paid=0))
    UpyaContract.objects.update(review="real")
    yesterday = timezone.now() - timedelta(days=1)
    assert reporting.change_since(1) is None  # no history, so no invented change
    reporting.take_snapshot(yesterday)
    reporting.take_snapshot(yesterday)
    assert PortfolioSnapshot.objects.count() == 1
    services.upsert_contract(contract(1, total=1000, paid=250))
    change = reporting.change_since(1)
    assert (change["difference"], change["percent"]) == (Decimal("-250"), Decimal("-25.0"))


def test_daily_full_copy_is_chosen_when_due(monkeypatch):
    from upya_sync.models import UpyaConnectionCheck

    UpyaConnectionCheck.objects.create(ok=True)
    asked = []
    monkeypatch.setattr(services, "start_sync", lambda **k: asked.append(k["full"]))
    services.refresh_if_due()
    old = timezone.now() - timedelta(minutes=30)
    run = UpyaSyncRun.objects.create(mode="full", status="success", started_at=old, finished_at=old)
    services.refresh_if_due()
    UpyaSyncRun.objects.filter(pk=run.pk).update(started_at=old - timedelta(days=2))
    services.refresh_if_due()
    assert asked == [True, False, True]


def test_background_copy_runs_only_on_the_server(monkeypatch):
    monkeypatch.delenv("RENDER", raising=False)
    assert background.start() is False


def test_hq_review_page_marks_and_audits():
    services.upsert_contract(contract(1))
    admin = get_user_model().objects.create_superuser("rev-admin", "r@example.invalid", "test-pass-123")
    web = Client()
    web.force_login(admin)
    session = web.session
    session["tenga_mfa_ok"] = True
    session.save()
    page = web.get(reverse("upya_review"))
    assert page.status_code == 200 and b"A00000001" in page.content
    web.post(reverse("upya_review"), {"mark": "real", "contract": [UpyaContract.objects.get().pk]})
    assert UpyaContract.objects.get().review == "real" and PortfolioSnapshot.objects.count() == 1
    assert AuditLog.objects.filter(action="upya_contracts_reviewed").count() == 1
    web.post(reverse("upya_review"), {"mark": "nonsense", "contract": [UpyaContract.objects.get().pk]})
    assert UpyaContract.objects.get().review == "real"
    assert web.get(reverse("upya_review") + "?show=real").status_code == 200
    assert web.get(reverse("upya_portfolio")).status_code == 200


def test_approved_but_unsigned_contracts_are_pipeline_not_portfolio():
    services.upsert_contract(contract(1, total=1000, paid=0, onboardingStatus="Signed"))
    services.upsert_contract(contract(2, status="LOCKED", total=5000, paid=0, onboardingStatus="Approved"))  # as Upya really reports them
    UpyaContract.objects.update(review="real")
    now = reporting.portfolio_now()
    assert (now["outstanding"], now["open_contracts"], now["locked_contracts"], now["pipeline"]) == (Decimal("1000"), 1, 0, 1)


def test_payments_upya_could_not_place_are_kept_but_not_counted():
    services.upsert_contract(contract(1, total=1000, paid=300))
    UpyaContract.objects.update(review="real")
    services.upsert_payment({**payment(1, None, 500)})
    pay(2, "A00000001", 100, timezone.now())
    pay(3, "A00000001", 200, timezone.now(), status="UNASSIGNED")
    assert UpyaPayment.objects.get(transaction_id="TX1").contract is None
    assert reporting.portfolio_now()["collected"] == 100 and reporting.coverage()["unmatched_payments"] == 1
    (gap,) = reporting.differences()
    assert gap["gap"] == 200
