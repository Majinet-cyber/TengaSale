"""Tenga Beam: HQ only, read-only, aggregates only, and figures that match the records."""
import json
from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.utils import assign_role
from portal.models import PaymentContract, PaymentTransaction, generate_contract_number, generate_payg_number

from . import beam


def contract(total, *, paid=0, due_days_ago=None, status=PaymentContract.STATUS_ACTIVE, daily="1000"):
    today = timezone.localdate()
    return PaymentContract.objects.create(
        contract_number=generate_contract_number(), payg_number=generate_payg_number(),
        customer_name="Synthetic Beam Customer", customer_phone="0880000000", customer_national_id="SYNTH0001",
        total_amount=Decimal(total), amount_paid=Decimal(paid), daily_price=Decimal(daily), term_months=3,
        status=status, due_date=today - timedelta(days=due_days_ago) if due_days_ago is not None else today + timedelta(days=5),
    )


class BeamAccessTests(TestCase):
    def setUp(self):
        cache.clear()
        User = get_user_model()
        self.hq = User.objects.create_user(username="beam-hq", password="test-pass-123")
        assign_role(self.hq, "hq")
        self.merchant = User.objects.create_user(username="beam-merchant", password="test-pass-123")
        assign_role(self.merchant, "merchant")
        self.underwriter = User.objects.create_user(username="beam-uw", password="test-pass-123")
        assign_role(self.underwriter, "underwriter")

    def test_only_hq_can_open_beam_or_its_data(self):
        for user in (self.merchant, self.underwriter):
            self.client.force_login(user)
            for name in ("hq_beam", "hq_beam_data"):
                response = self.client.get(reverse(name))
                self.assertNotEqual(response.status_code, 200, (user.username, name))
        self.client.logout()
        self.assertNotEqual(self.client.get(reverse("hq_beam_data")).status_code, 200)
        self.client.force_login(self.hq)
        self.assertEqual(self.client.get(reverse("hq_beam")).status_code, 200)
        self.assertEqual(self.client.get(reverse("hq_beam") + "?mode=tv").status_code, 200)
        self.assertEqual(self.client.get(reverse("hq_beam_data")).status_code, 200)

    def test_beam_is_read_only(self):
        self.client.force_login(self.hq)
        for name in ("hq_beam", "hq_beam_data"):
            self.assertEqual(self.client.post(reverse(name)).status_code, 405)

    def test_no_customer_details_reach_the_screen(self):
        contract("100000")
        self.client.force_login(self.hq)
        body = self.client.get(reverse("hq_beam_data")).content.decode()
        for private in ("Synthetic Beam Customer", "0880000000", "SYNTH0001"):
            self.assertNotIn(private, body)
        page = self.client.get(reverse("hq_beam") + "?mode=tv").content.decode()
        self.assertNotIn("Synthetic Beam Customer", page)


class BeamFigureTests(TestCase):
    def setUp(self):
        cache.clear()

    def test_outstanding_and_par_are_balance_weighted_from_due_dates(self):
        contract("100000", paid="20000")                      # current, 80,000 owed
        contract("50000", paid="10000", due_days_ago=10)      # 10 days late, 40,000 owed
        contract("30000", due_days_ago=40)                    # 40 days late, 30,000 owed
        contract("10000", due_days_ago=100)                   # 100 days late, 10,000 owed
        contract("90000", status=PaymentContract.STATUS_COMPLETED, due_days_ago=200)  # closed: ignored
        data = beam.snapshot(use_cache=False)
        total = 80000 + 40000 + 30000 + 10000
        self.assertEqual(data["finance"]["outstanding"]["value"], total)
        self.assertEqual(data["risk"]["overdue_balance"]["value"], 80000)
        self.assertEqual(data["risk"]["par_7"]["value"], round(80000 / total * 100, 1))
        self.assertEqual(data["risk"]["par_30"]["value"], round(40000 / total * 100, 1))
        self.assertEqual(data["risk"]["par_90"]["value"], round(10000 / total * 100, 1))

    def test_confirmed_deposits_reduce_the_balance_but_pending_ones_do_not(self):
        c = contract("100000")
        c.deposit_required = Decimal("20000")
        c.save(update_fields=["deposit_required"])
        for status, amount in (("paid", "15000"), ("pending", "5000")):
            PaymentTransaction.objects.create(
                payment_contract=c, provider=PaymentTransaction.PROVIDER_PAYCHANGU, amount=Decimal(amount),
                phone="0880000000", status=status, payment_type=PaymentTransaction.TYPE_DEPOSIT,
                paid_at=timezone.now() if status == "paid" else None)
        data = beam.snapshot(use_cache=False)
        self.assertEqual(data["finance"]["outstanding"]["value"], 85000)
        self.assertEqual(data["finance"]["deposits_today"]["value"], 15000)
        self.assertEqual(data["contracts"]["activated_today"]["value"], 1)

    def test_a_customer_who_never_paid_is_still_counted_late(self):
        c = contract("40000", due_days_ago=35)
        self.assertEqual(c.analytics_days_late, 0)  # the snapshot never moved
        self.assertEqual(beam.snapshot(use_cache=False)["risk"]["par_30"]["value"], 100.0)

    def test_expected_is_labelled_expected_and_unknowns_are_not_numbers(self):
        contract("100000", daily="1500")
        data = beam.snapshot(use_cache=False)
        self.assertEqual(data["finance"]["expected_today"]["kind"], beam.EXPECTED)
        self.assertEqual(data["finance"]["expected_today"]["value"], 1500)
        for key in ("gross_profit", "net_profit", "portfolio_yield"):
            self.assertIn(key, data["not_available"])
            self.assertNotIn(key, data["finance"])
        json.dumps(data)  # serialisable as sent to the screen

    def test_snapshot_is_cached_between_refreshes(self):
        cache.clear()
        first = beam.snapshot()
        contract("100000")
        self.assertEqual(beam.snapshot()["finance"]["outstanding"]["value"], first["finance"]["outstanding"]["value"])
        self.assertEqual(beam.snapshot(use_cache=False)["finance"]["outstanding"]["value"], 100000)
