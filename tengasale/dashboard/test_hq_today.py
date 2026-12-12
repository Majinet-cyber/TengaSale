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
        self.assertContains(response, "Nothing needs action right now.")
        self.assertContains(response, "Africa/Blantyre time")
