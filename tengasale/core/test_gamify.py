"""Gamification uses only real records and never invents numbers."""

from pathlib import Path

from datetime import date, datetime, timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.utils import assign_role
from applications.models import FinancingApplication
from applications.test_helpers import attach_complete_pricing
from commissions.models import Commission
from contracts.models import Contract
from core.business_hours import CAT_ZONE
from core.gamify import day_streak, merchant_progress, reviewer_progress


class StreakTests(TestCase):
    def test_streak_counts_consecutive_days_ending_today_or_yesterday(self):
        today = date(2026, 12, 13)
        d = lambda n: today - timedelta(days=n)
        self.assertEqual(day_streak({d(0), d(1), d(2)}, today), 3)
        self.assertEqual(day_streak({d(1), d(2)}, today), 2)   # not broken before today's first sale
        self.assertEqual(day_streak({d(2), d(3)}, today), 0)
        self.assertEqual(day_streak(set(), today), 0)


@override_settings(TENGA_OPERATING_MODE="demo", UPYA_ENABLED=False, ENABLE_UPYA=False)
class CelebrationTests(TestCase):
    def setUp(self):
        U = get_user_model()
        self.m = U.objects.create_user("g_m", password="pw-test-123")
        assign_role(self.m, "merchant")
        self.app = FinancingApplication.objects.create(created_by=self.m, status="contract_complete", customer_name="Thoko")
        attach_complete_pricing(self.app)
        self.contract = Contract.from_application(self.app)[0]
        self.client.force_login(self.m)

    def test_progress_from_real_completed_contracts(self):
        self.assertEqual(merchant_progress(self.m)["sales_today"], 0)
        self.contract.status = Contract.STATUS_COMPLETE
        self.contract.completed_at = timezone.now()
        self.contract.save()
        p = merchant_progress(self.m)
        self.assertEqual(p["sales_today"], 1)
        self.assertEqual(p["sales_week"], 1)
        self.assertEqual(p["streak"], 1)

    def test_complete_page_celebrates_with_real_commission_only(self):
        self.contract.status = Contract.STATUS_COMPLETE
        self.contract.completed_at = timezone.now()
        self.contract.save()
        html = self.client.get(reverse("contract_complete", args=[self.contract.id])).content.decode()
        self.assertIn('data-testid="celebration"', html)
        self.assertIn("Phone handed over!", html)
        self.assertNotIn("commission pending", html)  # none recorded → none shown
        Commission.objects.create(application=self.app, user=self.m, role=Commission.ROLE_MERCHANT,
                                  amount=3400, sale_amount=340000, commission_percent=1, status=Commission.STATUS_PENDING)
        html = self.client.get(reverse("contract_complete", args=[self.contract.id])).content.decode()
        self.assertIn("commission pending", html)
        # All celebration motion lives inside a "no preference" query, so reduced motion gets none.
        css = (Path(__file__).resolve().parent.parent / "static/css/tenga-flow.css").read_text(encoding="utf-8")
        query = css.index("@media (prefers-reduced-motion:no-preference)")
        self.assertEqual(css.count("animation:tf-woven"), 1)
        self.assertLess(query, css.index("animation:tf-woven"))
        self.assertIn("tenga-flow.css", html)

    def test_no_celebration_before_completion(self):
        html = self.client.get(reverse("contract_complete", args=[self.contract.id])).content.decode()
        self.assertNotIn('data-testid="celebration"', html)

    def test_reviewer_progress_counts_today(self):
        uw = get_user_model().objects.create_user("g_uw", password="x")
        FinancingApplication.objects.create(created_by=self.m, status="approved", reviewed_by=uw, reviewed_at=timezone.now())
        FinancingApplication.objects.create(created_by=self.m, status="rejected", reviewed_by=uw, reviewed_at=timezone.now())
        p = reviewer_progress(uw)
        self.assertEqual(p["decisions_today"], 2)
        self.assertEqual(p["approved_today"], 1)
