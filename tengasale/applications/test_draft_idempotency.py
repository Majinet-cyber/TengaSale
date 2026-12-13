"""One draft per deliberate start; duplicate-customer messages are opaque across merchants."""

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from accounts.utils import assign_role
from applications.models import FinancingApplication


class DraftIdempotencyTests(TestCase):
    def setUp(self):
        self.merchant = get_user_model().objects.create_user("draft_m", password="pw-test-123")
        assign_role(self.merchant, "merchant")
        self.client.force_login(self.merchant)

    def test_refresh_and_double_tap_create_one_case(self):
        url = reverse("new_application")
        first = self.client.get(url)
        second = self.client.get(url)
        third = self.client.get(url)
        self.assertEqual(first["Location"], second["Location"])
        self.assertEqual(second["Location"], third["Location"])
        self.assertEqual(FinancingApplication.objects.filter(created_by=self.merchant).count(), 1)

    def test_started_case_with_data_is_not_reused_as_blank(self):
        self.client.get(reverse("new_application"))
        app = FinancingApplication.objects.get(created_by=self.merchant)
        app.customer_name = "Chikondi Banda"
        app.save(update_fields=["customer_name"])
        self.client.get(reverse("new_application"))
        self.assertEqual(FinancingApplication.objects.filter(created_by=self.merchant).count(), 2)

    def test_blank_drafts_are_per_merchant(self):
        other = get_user_model().objects.create_user("draft_o", password="pw-test-123")
        assign_role(other, "merchant")
        self.client.get(reverse("new_application"))
        self.client.force_login(other)
        self.client.get(reverse("new_application"))
        self.assertEqual(FinancingApplication.objects.count(), 2)


class OpaqueDuplicateTests(TestCase):
    def test_other_merchant_sees_no_reference(self):
        owner = get_user_model().objects.create_user("dup_owner", password="pw-test-123")
        assign_role(owner, "merchant")
        other = get_user_model().objects.create_user("dup_other", password="pw-test-123")
        assign_role(other, "merchant")
        existing = FinancingApplication.objects.create(
            created_by=owner, status="active_contract",
            customer_name="Jane Banda", national_id="RQXFVZC9", customer_phone="990870616",
        )
        from applications.tests import valid_customer_data

        self.client.force_login(other)
        new_app = FinancingApplication.objects.create(created_by=other, status="started")
        r = self.client.post(reverse("edit_customer_details", args=[new_app.id]), valid_customer_data())
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "can&#x27;t start a new application right now")
        self.assertNotContains(r, existing.application_number)
        existing.refresh_from_db()
        self.assertEqual(existing.status, "active_contract")  # search never archives another case
