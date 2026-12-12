"""HQ Today at a glance (brief §7): counts come from confirmed records and each
tappable count opens exactly the records it counted."""
from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.utils import assign_role
from applications.models import FinancingApplication
from portal.models import PaymentContract, PaymentTransaction, generate_contract_number, generate_payg_number


class HQTodayTests(TestCase):
    def setUp(self):
        self.hq = get_user_model().objects.create_user(username="hq-today", password="test-pass-123")
        assign_role(self.hq, "hq")
        self.client.force_login(self.hq)
        self.merchant = get_user_model().objects.create_user(username="m-today", password="test-pass-123")
        assign_role(self.merchant, "merchant")
        self.contract = PaymentContract.objects.create(
            contract_number=generate_contract_number(), payg_number=generate_payg_number(),
            customer_name="Synthetic Customer", customer_phone="0880000000", total_amount=Decimal("100000"),
            daily_price=Decimal("1000"), term_months=3, status=PaymentContract.STATUS_ACTIVE,
        )

    def pay(self, amount, status="paid", when=None, contract=True):
        return PaymentTransaction.objects.create(
            payment_contract=self.contract if contract else None, provider=PaymentTransaction.PROVIDER_PAYCHANGU,
            amount=Decimal(amount), phone="0880000000", status=status, paid_at=when,
        )

    def test_collected_today_counts_only_confirmed_money_from_today(self):
        now = timezone.now()
        self.pay("5000", when=now)
        self.pay("7000", when=now - timedelta(days=2))
        self.pay("9000", status="processing")
        glance = self.client.get(reverse("hq_dashboard")).context["glance"]
        self.assertEqual((glance["collected_total"], glance["collected_count"]), (Decimal("5000"), 1))
        week = self.client.get(reverse("hq_dashboard") + "?period=7").context["glance"]
        self.assertEqual(week["collected_total"], Decimal("12000"))

    def test_awaiting_review_count_matches_the_list_it_opens(self):
        for status in ("submitted", "pending_review", "resubmitted", "approved"):
            FinancingApplication.objects.create(created_by=self.merchant, status=status, customer_name=f"Synthetic {status}")
        claimed = FinancingApplication.objects.create(created_by=self.merchant, status="pending_review", customer_name="Claimed")
        claimed.claimed_by = self.hq
        claimed.save(update_fields=["claimed_by"])
        response = self.client.get(reverse("hq_dashboard"))
        self.assertEqual(response.context["glance"]["awaiting_review"], 3)
        self.assertContains(response, "?status=awaiting_review")
        listing = self.client.get(reverse("hq_applications") + "?status=awaiting_review")
        names = {a.customer_name for a in listing.context["apps"]}
        self.assertEqual(names, {"Synthetic submitted", "Synthetic pending_review", "Synthetic resubmitted"})

    def test_reconcile_count_and_attention_rows(self):
        self.pay("1000", status="processing")
        self.pay("2000", status="pending")
        response = self.client.get(reverse("hq_dashboard"))
        glance = response.context["glance"]
        self.assertEqual(glance["to_reconcile"], 2)
        self.assertIn("payments", [row["key"] for row in glance["attention"]])
        self.assertContains(response, 'data-testid="glance-manage-products"')

    def test_empty_day_is_honest(self):
        response = self.client.get(reverse("hq_dashboard"))
        self.assertContains(response, "No confirmed payments today")
        self.assertContains(response, "You’re up to date.")
        self.assertContains(response, 'data-testid="glance-manage-products"')  # quick actions stay
        self.assertContains(response, "No confirmed payments in the last 7 days.")
        self.assertNotContains(response, 'class="hq-bars"')

    def test_created_yesterday_confirmed_today_counts_today_and_drills_through(self):
        txn = self.pay("7000", when=timezone.now())
        PaymentTransaction.objects.filter(pk=txn.pk).update(created_at=timezone.now() - timedelta(days=1, hours=2))
        self.pay("999", when=timezone.now() - timedelta(days=2))  # outside today
        glance = self.client.get(reverse("hq_dashboard")).context["glance"]
        self.assertEqual((glance["collected_total"], glance["collected_count"]), (Decimal("7000"), 1))
        page = self.client.get(reverse("hq_payment_collections") + "?period=1")
        self.assertEqual([t.pk for t in page.context["transactions"]], [txn.pk])
        self.assertEqual(page.context["paid_period_count"], 1)
        self.assertContains(page, 'data-testid="collections-paid-period"')
        week = self.client.get(reverse("hq_payment_collections") + "?period=7")
        self.assertEqual(week.context["paid_period_count"], 2)

    def test_daily_chart_is_a_labelled_rolling_week(self):
        self.pay("5000", when=timezone.now())
        response = self.client.get(reverse("hq_dashboard"))
        rows = response.context["glance"]["daily"]["rows"]
        self.assertEqual(len(rows), 7)
        self.assertTrue(rows[-1]["is_today"])
        self.assertEqual(rows[-1]["amount"], Decimal("5000"))
        self.assertContains(response, "Last 7 days · MWK")
        self.assertContains(response, 'class="hq-bars"')

    def test_failed_figures_show_retry_not_zero(self):
        from unittest import mock
        with mock.patch("dashboard.today.today_at_a_glance", side_effect=RuntimeError("db down")):
            response = self.client.get(reverse("hq_dashboard"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'data-testid="glance-error"')
        self.assertContains(response, "Retry")
        self.assertNotContains(response, "No confirmed payments today")

    def test_period_heading_follows_selector(self):
        self.assertContains(self.client.get(reverse("hq_dashboard") + "?period=7"), "Last 7 days at a glance")
        self.assertContains(self.client.get(reverse("hq_dashboard") + "?period=30"), "Last 30 days at a glance")
