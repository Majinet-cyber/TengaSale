"""Merchant Home: one urgent case with a specific action; honest after-hours notice."""

from datetime import datetime
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.utils import assign_role
from applications.models import ApplicationCorrection, FinancingApplication
from core.business_hours import CAT_ZONE, after_hours_notice


class MerchantHomeTests(TestCase):
    def setUp(self):
        self.m = get_user_model().objects.create_user("mh_m", password="pw-test-123")
        assign_role(self.m, "merchant")
        self.client.force_login(self.m)

    def home(self):
        return self.client.get(reverse("merchant_dashboard")).content.decode()

    def test_returned_id_photo_becomes_fix_id_photo(self):
        app = FinancingApplication.objects.create(created_by=self.m, status="sent_back",
                                                  customer_name="Thoko Phiri", reviewed_at=timezone.now())
        ApplicationCorrection.objects.create(application=app, field_name="id_back_image",
                                             label="ID back photo", note="Blurred, retake in good light")
        html = self.home()
        self.assertIn('data-testid="merchant-urgent-case"', html)
        self.assertIn("Fix ID back photo", html)
        self.assertIn("Blurred, retake in good light", html)
        self.assertIn(reverse("kyc_capture", args=[app.id]), html)

    def test_approved_case_shows_continue_setup(self):
        FinancingApplication.objects.create(created_by=self.m, status="approved", customer_name="Chikondi")
        html = self.home()
        self.assertIn("Continue setup", html)

    def test_no_urgent_card_when_nothing_needs_work(self):
        self.assertNotIn('data-testid="merchant-urgent-case"', self.home())

    def test_after_hours_notice_only_when_true(self):
        sunday = datetime(2026, 12, 13, 10, 0, tzinfo=CAT_ZONE)
        monday_noon = datetime(2026, 12, 14, 12, 0, tzinfo=CAT_ZONE)
        friday_night = datetime(2026, 12, 18, 20, 0, tzinfo=CAT_ZONE)
        self.assertEqual(after_hours_notice(sunday), "Reviews resume tomorrow at 09:00. You can still start and submit applications.")
        self.assertEqual(after_hours_notice(monday_noon), "")
        self.assertIn("tomorrow at 09:00", after_hours_notice(friday_night))  # Saturday opens 09:00


class TopNoticeTests(TestCase):
    def setUp(self):
        self.m = get_user_model().objects.create_user("tn_m", password="pw-test-123")
        assign_role(self.m, "merchant")
        self.client.force_login(self.m)

    def test_after_hours_notice_is_pinned_at_top_of_every_page(self):
        with mock.patch("core.business_hours.after_hours_notice", return_value="Reviews resume tomorrow at 09:00."):
            html = self.client.get(reverse("merchant_dashboard")).content.decode()
        self.assertIn('class="tenga-top-notice"', html)
        self.assertLess(html.index('class="tenga-top-notice"'), html.index("merchant-greeting"))

    def test_no_notice_during_hours(self):
        with mock.patch("core.business_hours.after_hours_notice", return_value=""):
            html = self.client.get(reverse("merchant_dashboard")).content.decode()
        self.assertNotIn('class="tenga-top-notice"', html)

    def test_icons_and_font_are_self_hosted(self):
        html = self.client.get(reverse("merchant_dashboard")).content.decode()
        self.assertIn("vendor/bootstrap-icons/bootstrap-icons.min.css", html)
        self.assertIn("css/tenga-look.css", html)
        self.assertNotIn("cdn.jsdelivr.net/npm/bootstrap-icons", html)
        self.assertNotIn("cdn.jsdelivr.net/npm/alpinejs", html)
