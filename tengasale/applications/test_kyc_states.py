"""Capture page: capture first, no Didit marketing, honest verification states."""

import shutil
import tempfile

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from accounts.utils import assign_role
from applications.models import FinancingApplication


class KycStatesTests(TestCase):
    def setUp(self):
        from applications.test_helpers import attach_complete_pricing  # same fixture as KYCCaptureTests

        self.media = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.media, True)
        override = override_settings(MEDIA_ROOT=self.media)
        override.enable()
        self.addCleanup(override.disable)
        user = get_user_model().objects.create_user("kyc_m", password="pw-test-123")
        assign_role(user, "merchant")
        self.client.force_login(user)
        self.app = FinancingApplication.objects.create(created_by=user)
        attach_complete_pricing(self.app)

    def get(self):
        r = self.client.get(reverse("kyc_capture", args=[self.app.id]))
        self.assertEqual(r.status_code, 200, r.get("Location"))
        return r.content.decode()

    @override_settings(DIDIT_API_KEY="", DIDIT_WORKFLOW_ID="", REQUIRE_DIDIT_KYC_BEFORE_APPROVAL=False)
    def test_optional_unconfigured_shows_manual_flow_only(self):
        html = self.get()
        self.assertNotIn("powered by Didit", html)
        self.assertNotIn("didit-start-kyc-btn", html)
        self.assertNotIn("Verification is unavailable", html)
        self.assertIn("Capture ID front", html)

    @override_settings(DIDIT_API_KEY="", DIDIT_WORKFLOW_ID="", REQUIRE_DIDIT_KYC_BEFORE_APPROVAL=True)
    def test_mandatory_unavailable_says_so_plainly(self):
        html = self.get()
        self.assertIn("Verification is unavailable. Save and try again or contact support.", html)
        self.assertNotIn("DIDIT_", html)

    @override_settings(DIDIT_API_KEY="k", DIDIT_WORKFLOW_ID="w", REQUIRE_DIDIT_KYC_BEFORE_APPROVAL=False)
    def test_configured_shows_compact_row_after_capture(self):
        html = self.get()
        self.assertIn("Start check", html)
        self.assertLess(html.index("Capture ID front"), html.index('id="didit-kyc-card"'))
