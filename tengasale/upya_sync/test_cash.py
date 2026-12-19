"""Collections: every bar, total, list and file is the same set of confirmed Upya payments."""
from datetime import datetime, timedelta
from decimal import Decimal

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone

from upya_sync.models import UpyaContract, UpyaPayment

pytestmark = pytest.mark.django_db


@pytest.fixture
def hq(client):
    client.force_login(get_user_model().objects.create_superuser("cash-admin", "c@example.invalid", "test-pass-123"))
    session = client.session
    session["tenga_mfa_ok"] = True
    session.save()
    return client


@pytest.fixture
def contract():
    return UpyaContract.objects.create(contract_number="A00000001", status="ENABLED", onboarding_status="Signed", review="real", client_name="Cash One")


def pay(c, amount, at, status="ACCEPTED", **kw):
    return UpyaPayment.objects.create(fingerprint=f"c{UpyaPayment.objects.count()}", contract=c, contract_number=c.contract_number,
                                      amount=amount, status=status, paid_at=timezone.make_aware(at), **kw)


def show(hq, query):
    return hq.get(reverse("hq_payment_collections") + "?" + query).context


def test_year_month_day_and_hour_agree(hq, contract):
    for day, hour, amount in ((3, 9, 100), (3, 9, 50), (3, 23, 25), (20, 0, 10)):
        pay(contract, amount, datetime(2026, 11, day, hour, 30))
    pay(contract, 999, datetime(2026, 12, 1, 0, 0))
    pay(contract, 500, datetime(2026, 11, 3, 9, 40), status="REVERSED")
    month = show(hq, "month=2026-11")
    assert month["total"]["total"] == 185 == sum(b["total"] for b in month["bars"]) and len(month["bars"]) == 30
    bar = next(b for b in month["bars"] if b["label"] == "3")
    day = show(hq, bar["query"])
    assert day["total"]["total"] == 175 == bar["total"] == sum(b["total"] for b in day["bars"]) and len(day["bars"]) == 24
    hour = show(hq, next(b for b in day["bars"] if b["label"] == "09")["query"])
    assert hour["total"]["total"] == 150 and [p.amount for p in hour["page"]] == [50, 100]
    assert day["uncounted"] == 1 and [p.status for p in show(hq, "day=2026-11-03&show=other")["page"]] == ["REVERSED"]


def test_only_real_contracts_count_and_nothing_shows_before_review(hq, contract):
    pay(contract, 70, datetime(2026, 11, 3, 9, 0))
    UpyaContract.objects.update(review="")
    page = hq.get(reverse("hq_payment_collections") + "?month=2026-11")
    assert page.context["total"]["total"] == 0 and b"No totals yet" in page.content and b"Cash One" not in page.content


def test_files_match_the_page(hq, contract):
    pay(contract, 70, datetime(2026, 11, 3, 9, 0))
    UpyaContract.objects.update(client_name="=1+1")
    url = reverse("hq_payment_collections") + "?month=2026-11&export="
    text = hq.get(url + "csv").content.decode()
    assert len(text.strip().splitlines()) == 2 and "'=1+1" in text and "70" in text
    assert hq.get(url + "pdf")["Content-Type"] == "application/pdf"


def test_odd_addresses_fall_back_to_this_month(hq, contract):
    pay(contract, Decimal("5"), timezone.localtime().replace(tzinfo=None) - timedelta(seconds=1))
    for query in ("", "day=x", "month=2026-13", "month=9999-12", "period=99", "hour=77", "day=0001-01-01"):
        assert hq.get(reverse("hq_payment_collections") + "?" + query).status_code == 200, query


def test_reports_page_offers_only_what_a_role_may_open(hq, client):
    from accounts.models import RoleAssignment, StaffRole
    from accounts.utils import assign_role

    assert b"Merchant payouts" in hq.get(reverse("hq_reports")).content
    board = get_user_model().objects.create_user("cash-board", password="test-pass-123")
    assign_role(board, "hq")
    RoleAssignment.objects.create(user=board, staff_role=StaffRole.objects.get(name="Board Member"))
    client.force_login(board)
    page = client.get(reverse("hq_reports")).content
    assert b"Portfolio report" in page and b"Merchant payouts" not in page and b"Payments, 12 months" not in page
