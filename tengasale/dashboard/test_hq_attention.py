"""HQ: every new attention count opens its filtered worklist; retry is safe and audited."""

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from accounts.utils import assign_role
from applications.models import FinancingApplication
from core.models import AuditLog
from dashboard.today import today_at_a_glance
from upya_sync.models import UpyaOutboxItem


class HqAttentionTests(TestCase):
    def setUp(self):
        U = get_user_model()
        self.hq = U.objects.create_user("att_hq", password="pw-test-123")
        assign_role(self.hq, "hq")
        m = U.objects.create_user("att_m", password="pw-test-123")
        self.app = FinancingApplication.objects.create(created_by=m, status="approved", customer_name="Thoko")
        self.item = UpyaOutboxItem.objects.create(operation="create_client", operation_key="create_client:x",
                                                  application=self.app, status="needs_reconcile",
                                                  last_error="Upya did not respond in time.")
        self.client.force_login(self.hq)

    def test_rows_present_with_counts(self):
        rows = {r["key"]: r for r in today_at_a_glance()["attention"]}
        self.assertEqual(rows["transfers"]["count"], 1)
        self.assertEqual(rows["match"]["count"], 1)

    def test_counts_open_filtered_worklists(self):
        r = self.client.get(reverse("upya_outbox") + "?status=attention")
        self.assertContains(r, self.app.application_number)
        self.assertContains(r, "Check and retry")
        r = self.client.get(reverse("hq_applications") + "?status=awaiting_match")
        self.assertContains(r, self.app.application_number)

    def test_retry_requeues_and_audits(self):
        self.client.post(reverse("upya_outbox"), {"item_id": self.item.pk})
        self.item.refresh_from_db()
        self.assertEqual(self.item.status, "pending")
        self.assertTrue(AuditLog.objects.filter(action="upya_outbox_retry", object_id=str(self.item.pk)).exists())

    def test_merchant_cannot_open_worklist(self):
        m = get_user_model().objects.get(username="att_m")
        assign_role(m, "merchant")
        self.client.force_login(m)
        r = self.client.get(reverse("upya_outbox"))
        self.assertNotEqual(r.status_code, 200)
