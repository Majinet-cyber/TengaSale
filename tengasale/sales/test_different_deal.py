"""Underwriter 'Request a different deal': back to the merchant, re-consent, fresh review."""

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.utils import assign_role
from applications.models import ApplicationCorrection, FinancingApplication
from applications.test_helpers import attach_complete_pricing


class DifferentDealTests(TestCase):
    def setUp(self):
        U = get_user_model()
        self.merchant = U.objects.create_user("dd_m", password="pw-test-123")
        assign_role(self.merchant, "merchant")
        self.uw = U.objects.create_user("dd_uw", password="pw-test-123")
        assign_role(self.uw, "underwriter")
        self.app = FinancingApplication.objects.create(
            created_by=self.merchant, status="under_review", review_status="under_review",
            claimed_by=self.uw, claimed_at=timezone.now(), customer_name="Thoko Phiri",
            agreed_to_terms=True,
        )
        attach_complete_pricing(self.app)
        self.client.force_login(self.uw)
        self.url = reverse("sales_final_review", args=[self.app.id])

    def test_reason_required(self):
        self.client.post(self.url, {"decision": "request_different_deal", "deal_reason": ""})
        self.app.refresh_from_db()
        self.assertEqual(self.app.status, "under_review")

    def test_sends_back_with_deal_correction_and_resets_consent(self):
        r = self.client.post(self.url, {"decision": "request_different_deal",
                                        "deal_reason": "Offer a lower daily payment"})
        self.assertEqual(r.status_code, 302)
        self.app.refresh_from_db()
        self.assertEqual(self.app.status, "sent_back")
        self.assertFalse(self.app.agreed_to_terms)
        corr = ApplicationCorrection.objects.get(application=self.app, resolved=False)
        self.assertEqual(corr.field_name, "selected_deal")
        self.assertIn("/device/", self.app.get_correction_url_for_field("selected_deal"))
        self.assertIsNotNone(self.app.deal_id)  # price/deal untouched until the merchant chooses

    def test_stale_second_decision_is_ignored(self):
        self.client.post(self.url, {"decision": "request_different_deal", "deal_reason": "Lower payment"})
        self.client.post(self.url, {"decision": "reject", "reject_reason": "Other"})
        self.client.post(self.url, {"decision": "request_different_deal", "deal_reason": "Again"})
        self.app.refresh_from_db()
        self.assertEqual(self.app.status, "sent_back")
        self.assertEqual(ApplicationCorrection.objects.filter(application=self.app).count(), 1)

    def test_page_offers_all_four_decisions(self):
        html = self.client.get(self.url).content.decode()
        for label in ('value="approve"', "Reject", "Request corrections", "Request a different deal"):
            self.assertIn(label, html)
