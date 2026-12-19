"""Tenga Beam: HQ only, totals only, and every money figure is Upya's."""
import json
from datetime import timedelta
from decimal import Decimal

import pytest
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.urls import reverse
from django.utils import timezone

from accounts.utils import assign_role
from dashboard import beam, milestones
from dashboard.models import BeamVisit, Milestone
from upya_sync import reporting
from upya_sync.models import UpyaContract, UpyaPayment, UpyaSchedule, UpyaSyncRun

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def clean():
    cache.clear()
    Milestone.objects.all().delete()


def contract(n, *, owed=800, total=1000, review="real", **kw):
    values = {"status": "ENABLED", "onboarding_status": "Signed", "client_name": "Private Person", "product_name": "Phone X",
              "total_cost": total, "total_paid": total - owed, "remaining_debt": owed, "signing_date": timezone.now() - timedelta(days=90), **kw}
    return UpyaContract.objects.create(contract_number=f"A0000000{n}", review=review, **values)


def pay(c, amount, at=None, **kw):
    n = UpyaPayment.objects.count() + 1
    return UpyaPayment.objects.create(fingerprint=f"p{n}", contract=c, contract_number=c.contract_number, amount=amount,
                                      paid_at=at or timezone.now(), **{"status": "ACCEPTED", **kw})


def due(c, days_ago, missing, amount=100):
    UpyaSchedule.objects.create(upya_id=f"{c.contract_number}-{days_ago}", contract_number=c.contract_number, amount=amount,
                                missing_amount=missing, due_at=timezone.now() - timedelta(days=days_ago))


def copied(at=None):
    at = at or timezone.now()
    return UpyaSyncRun.objects.create(mode="full", status=UpyaSyncRun.STATUS_SUCCESS, started_at=at, finished_at=at)


def person(client, role="hq", name=None):
    user = get_user_model().objects.create_user(username=name or f"beam-{role}", password="test-pass-123")
    assign_role(user, role)
    client.force_login(user)
    return user


PAGES = ("hq_beam", "hq_beam_data", "hq_beam_investor", "hq_beam_investor_data", "hq_beam_milestones")


@pytest.mark.parametrize("role", ["merchant", "underwriter"])
def test_other_roles_are_kept_out(client, role):
    person(client, role)
    for name in PAGES:
        assert client.get(reverse(name)).status_code != 200, name


def test_pages_open_for_hq_and_the_figures_cannot_be_posted_to(client):
    person(client)
    for name in PAGES:
        assert client.get(reverse(name)).status_code == 200, name
    assert client.get(reverse("hq_beam") + "?mode=tv").status_code == 200
    for name in PAGES[:4]:
        assert client.post(reverse(name)).status_code == 405


def test_beam_and_hq_give_the_same_figures():
    pay(contract(1), 200)
    contract(2, review="test", owed=5000)
    contract(3, review="", owed=7000)
    contract(4, owed=0, status="LOCKED", onboarding_status="Approved")
    copied()
    data, hq = beam.snapshot(use_cache=False), reporting.portfolio_now()
    assert data["finance"]["outstanding"]["value"] == hq["outstanding"] == 800
    assert data["finance"]["cash_total"]["value"] == hq["collected"] == 200
    assert data["contracts"]["active_contracts"]["value"] == 1 and data["contracts"]["waiting_signature"]["value"] == 1
    assert data["source"]["waiting"] == 1 and data["source"]["stale"] is False


def test_a_changed_upya_payment_changes_beam_and_hq_once():
    c = contract(1)
    p = pay(c, 200)
    assert beam.snapshot(use_cache=False)["finance"]["cash_today"]["value"] == 200
    p.amount = 350
    p.save()
    assert beam.snapshot(use_cache=False)["finance"]["cash_today"]["value"] == 350 == reporting.portfolio_now()["collected"]
    p.status = "REVERSED"
    p.save()
    assert beam.snapshot(use_cache=False)["finance"]["cash_today"]["value"] == 0


def test_nothing_reviewed_means_no_figures_not_zero():
    contract(1, review="")
    data = beam.snapshot(use_cache=False)
    for key in ("outstanding", "cash_today", "cash_total", "originated", "due_today", "repayment_rate"):
        assert data["finance"][key]["value"] is None, key
    assert data["collections"] is None and data["risk"]["par_30"]["value"] is None
    assert data["milestones"] == {"known": False, "reached": [], "next": []}


def test_collections_add_up_in_every_view():
    c, now = contract(1), timezone.now()
    for ago in (0, 0, 1, 20, 70):
        pay(c, 100, now - timedelta(days=ago))
    data = beam.snapshot(use_cache=False)
    assert sum(r["total"] for r in data["collections"]["hour"]) == data["finance"]["cash_today"]["value"] == 200
    assert sum(r["total"] for r in data["collections"]["day"]) == data["finance"]["cash_month"]["value"]
    assert sum(r["total"] for r in data["collections"]["month"]) == data["finance"]["cash_total"]["value"] == 500


def test_lateness_is_weighted_and_unknown_contracts_are_stated():
    on_time, late, unknown = contract(1, owed=600), contract(2, owed=400), contract(3, owed=1000)
    due(on_time, 10, 0)
    due(late, 40, 60)
    risk = beam.snapshot(use_cache=False)["risk"]
    assert risk["par_30"]["value"] == 40.0 and risk["par_90"]["value"] == 0.0
    assert risk["unknown_lateness"]["value"] == 50.0 and risk["missing_now"]["value"] == 60
    assert risk["phones"] == [{"name": "Phone X", "contracts": 3, "outstanding": 2000, "par_30": 40.0}] and unknown


def test_no_personal_details_leave_the_server(client):
    pay(contract(1), 200)
    copied()
    person(client)
    for name in PAGES[:4]:
        body = client.get(reverse(name)).content.decode()
        assert "Private Person" not in body and "A00000001" not in body, name


def test_investor_view_is_smaller_on_the_server(client):
    pay(contract(1), 200)
    for n in (2, 3, 4):
        contract(n, product_name="Phone Y")
    copied()
    person(client)
    data = client.get(reverse("hq_beam_investor_data")).json()
    assert "operations" not in data and "away" not in data and "hour" not in data["collections"]
    assert "commissions_month" not in data["finance"] and "awaiting_review" not in data["contracts"]
    assert [p["name"] for p in data["risk"]["phones"]] == ["Phone Y"]  # one contract is too few to show
    assert data["finance"]["outstanding"]["value"] == 3200
    page = client.get(reverse("hq_beam_investor")).content.decode()
    assert "Latest payments" not in page and "commissions_month" not in page


def test_investor_role_opens_only_the_investor_view(client):
    from accounts.models import StaffRole, RoleAssignment

    user = person(client, name="beam-investor")
    role = StaffRole.objects.get(name="Investor")
    RoleAssignment.objects.create(user=user, staff_role=role)
    assert client.get(reverse("hq_beam_investor")).status_code == 200
    assert client.get(reverse("hq_beam_investor_data")).status_code == 200
    for name in ("hq_beam", "hq_beam_data", "hq_beam_milestones"):
        assert client.get(reverse(name)).status_code == 403, name


def test_read_only_staff_can_dismiss_their_own_summary_but_not_set_milestones(client):
    from accounts.models import StaffRole, RoleAssignment

    user = person(client, name="beam-board")
    RoleAssignment.objects.create(user=user, staff_role=StaffRole.objects.get(name="Board Member"))
    contract(1)
    copied()
    assert client.post(reverse("hq_beam_seen"), {"until": timezone.now().isoformat()}).status_code == 204
    assert client.post(reverse("hq_beam_milestones"), {"metric": "signed", "threshold": "3"}).status_code == 403
    assert not Milestone.objects.exists()


# ── while you were away ──────────────────────────────────────────────────────

def test_away_counts_real_payments_since_this_persons_last_visit(client):
    me, now = person(client), timezone.now()
    c = contract(1)
    pay(c, 500, now - timedelta(hours=9))
    first = copied(now - timedelta(hours=5))
    assert beam.away(me) == {"first": True, "until": first.started_at.isoformat()}
    beam.acknowledge(me, first.started_at)
    assert beam.away(me) is None
    pay(c, 70, now - timedelta(hours=2))
    copied(now - timedelta(minutes=5))
    pay(c, 999, now - timedelta(minutes=1))  # after the last copy: not claimed yet
    gone = beam.away(me)
    assert (gone["cash"], gone["payments"], gone["earlier"]) == (70, 1, 0)
    pay(c, 40, now - timedelta(hours=20))  # an old payment that arrived late
    assert beam.away(me)["earlier"] == 40
    other = get_user_model().objects.create_user("beam-other", password="test-pass-123")
    assert beam.away(other)["first"] is True


def test_away_can_be_negative_after_a_reversal_and_never_moves_back(client):
    me, now = person(client), timezone.now()
    p = pay(contract(1), 500, now - timedelta(hours=9))
    first = copied(now - timedelta(hours=5))
    beam.acknowledge(me, first.started_at)
    p.status = "REVERSED"
    p.save()
    last = copied(now - timedelta(minutes=5))
    assert beam.away(me)["earlier"] == -500
    beam.acknowledge(me, now + timedelta(days=3))  # a wrong clock cannot skip ahead of the copy
    assert BeamVisit.objects.get(user=me).seen_until == last.started_at
    beam.acknowledge(me, now - timedelta(days=3))
    assert BeamVisit.objects.get(user=me).seen_until == last.started_at


# ── milestones ───────────────────────────────────────────────────────────────

def test_a_milestone_is_reached_once_with_its_real_date_and_corrected_when_undone():
    m = Milestone.objects.create(metric="collected", threshold=300)
    c, now = contract(1), timezone.now()
    pay(c, 200, now - timedelta(days=9))
    assert milestones.evaluate() == 0
    crossing = pay(c, 150, now - timedelta(days=4))
    pay(c, 100, now - timedelta(days=1))
    assert milestones.evaluate() == 1 and milestones.evaluate() == 0
    m.refresh_from_db()
    assert m.status == "achieved" and m.date_proven and m.achieved_at == crossing.paid_at and m.observed_value == 450
    crossing.status = "REVERSED"
    crossing.save()
    UpyaPayment.objects.filter(amount=100).update(status="REVERSED")
    milestones.evaluate()
    m.refresh_from_db()
    assert m.status == "corrected" and m.corrected_at
    assert milestones.progress()["reached"] == [] and milestones.progress()["next"][0]["value"] == 200
    pay(c, 400, now)
    assert milestones.evaluate() == 0  # crossing again is not a second celebration
    m.refresh_from_db()
    assert m.status == "achieved" and m.achieved_at == crossing.paid_at


def test_balance_milestone_is_marked_first_seen():
    Milestone.objects.create(metric="outstanding", threshold=500)
    contract(1)
    assert milestones.evaluate() == 1
    assert milestones.progress()["reached"][0]["proven"] is False


def test_milestones_wait_until_every_contract_is_reviewed():
    Milestone.objects.create(metric="signed", threshold=1)
    contract(1)
    contract(2, review="")
    assert milestones.evaluate() == 0


def test_quality_needs_enough_contracts():
    Milestone.objects.create(metric="on_time", threshold=90, min_sample=2)
    c = contract(1)
    due(c, 5, 0)
    assert milestones.evaluate() == 0
    due(contract(2), 5, 0)
    assert milestones.evaluate() == 1


def test_hq_can_add_and_switch_milestones(client):
    person(client)
    url = reverse("hq_beam_milestones")
    client.post(url, {"metric": "collected", "threshold": "2,000,000"})
    m = Milestone.objects.get()
    assert m.threshold == Decimal("2000000") and m.label == "MWK 2 million collected" and m.status == "waiting"
    for bad in ({"metric": "collected", "threshold": "-5"}, {"metric": "nope", "threshold": "5"}, {"metric": "on_time", "threshold": "101"},
                {"metric": "signed", "threshold": "NaN"}):
        client.post(url, bad)
    assert Milestone.objects.count() == 1
    client.post(url, {"action": "switch", "id": m.pk})
    m.refresh_from_db()
    assert m.active is False
    json.dumps(beam.snapshot(use_cache=False))
