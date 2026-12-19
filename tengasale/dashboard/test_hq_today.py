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

    def test_systems_never_claim_to_work_without_evidence(self):
        response = self.client.get(reverse("hq_dashboard"))
        rows = {r["key"]: r for r in response.context["systems"]}
        self.assertEqual(set(rows), {"upya", "locking", "payments", "credit"})
        self.assertFalse([k for k, r in rows.items() if r["level"] == "ok"])
        self.assertIn("no confirmed payment yet", rows["payments"]["text"])

    def test_contracts_waiting_for_activation_are_not_hidden(self):
        response = self.client.get(reverse("hq_dashboard"))
        self.assertContains(response, 'data-testid="waiting-activation"')

    def test_upya_money_replaces_tengas_ledger_only_after_a_real_copy(self):
        from upya_sync.models import UpyaContract, UpyaPayment, UpyaSyncRun
        from .today import collected, portfolio_from_upya

        UpyaContract.objects.create(contract_number="A10000001", status="LOCKED", remaining_debt=Decimal("900"))
        for key, status in (("p1", "ACCEPTED"), ("p2", "REJECTED")):
            UpyaPayment.objects.create(fingerprint=key, contract_number="A10000001", status=status,
                                       amount=Decimal("55"), paid_at=timezone.now())
        self.assertIsNone(portfolio_from_upya())
        self.assertNotEqual(collected(1), (Decimal("55"), 1))
        UpyaSyncRun.objects.create(mode="full", trigger="test", status=UpyaSyncRun.STATUS_SUCCESS, finished_at=timezone.now())
        self.assertEqual(collected(1), (Decimal("0"), 0))  # copied but nobody has said it is real
        self.assertContains(self.client.get(reverse("hq_dashboard")), 'data-testid="portfolio-unreviewed"')
        UpyaContract.objects.update(review="real")
        UpyaPayment.objects.update(contract=UpyaContract.objects.get())
        self.assertEqual(collected(1), (Decimal("55"), 1))
        self.assertEqual((portfolio_from_upya()["outstanding"], portfolio_from_upya()["locked"]), (Decimal("900"), 1))
        page = self.client.get(reverse("hq_dashboard"))
        self.assertContains(page, 'data-testid="portfolio-upya"')
        self.assertContains(page, "from Upya")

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

    def test_the_collected_figure_opens_exactly_the_payments_it_counted(self):
        from upya_sync.models import UpyaContract, UpyaPayment, UpyaSyncRun

        contract = UpyaContract.objects.create(contract_number="A10000002", status="ENABLED", onboarding_status="Signed", review="real")
        for key, days in (("t1", 0), ("t2", 2)):
            UpyaPayment.objects.create(fingerprint=key, contract=contract, contract_number="A10000002", status="ACCEPTED",
                                       amount=Decimal("70"), paid_at=timezone.now() - timedelta(days=days))
        UpyaSyncRun.objects.create(mode="full", trigger="test", status=UpyaSyncRun.STATUS_SUCCESS, finished_at=timezone.now())
        for days, count in ((1, 1), (7, 2)):
            glance = self.client.get(reverse("hq_dashboard") + f"?days={days}")
            self.assertContains(glance, reverse("hq_payment_collections") + "?period=")
            page = self.client.get(reverse("hq_payment_collections") + f"?period={days}")
            self.assertEqual((page.context["total"]["count"], len(page.context["page"].object_list)), (count, count))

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
