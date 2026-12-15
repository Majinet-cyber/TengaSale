"""Tenga Flow: the Weave, one status vocabulary, and the activity centre."""
from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from accounts.utils import assign_role
from applications.lifecycle import journey, status_for
from applications.models import FinancingApplication
from core.templatetags.tenga_flow import application_steps, mask_id
from core.weave import weave_strip
from notifications.models import Notification


class WeaveTests(SimpleTestCase):
    def test_only_confirmed_steps_are_coloured(self):
        html = weave_strip("REF-1", 3, 7)
        self.assertEqual((html.count("is-woven"), html.count("tf-weave__warp")), (3, 4))

    def test_pattern_belongs_to_its_reference(self):
        self.assertEqual(weave_strip("REF-1", 3, 7), weave_strip("REF-1", 3, 7))
        self.assertNotEqual(weave_strip("REF-1", 3, 7), weave_strip("REF-2", 3, 7))

    def test_label_is_escaped(self):
        self.assertNotIn("<b>", weave_strip("x", 1, 2, label='"><b>'))

    def test_steps_and_masking(self):
        progress = application_steps(3)
        self.assertEqual(progress["woven"], 4)
        self.assertEqual([s["state"] for s in progress["steps"]], ["done", "done", "current"] + ["todo"] * 4)
        self.assertEqual(mask_id("350000000009999", 4), "•••••9999")


class LifecycleTests(SimpleTestCase):
    def test_activated_only_when_the_contract_is_active(self):
        for value in ("approved", "locking", "device_locked", "deposit_pending", "rejected"):
            app = FinancingApplication(status=value)
            self.assertNotEqual(journey(app)[-1]["state"], "done", value)
        self.assertEqual(journey(FinancingApplication(status="completed"))[-1]["state"], "done")

    def test_every_stored_status_has_a_label(self):
        for value, _label in FinancingApplication._meta.get_field("status").choices:
            self.assertTrue(status_for(FinancingApplication(status=value)).label)


class ActivityCentreTests(TestCase):
    def setUp(self):
        users = get_user_model().objects
        self.a, self.b = (users.create_user(n, password="pw-test-123") for n in ("act_a", "act_b"))
        for user in (self.a, self.b):
            assign_role(user, "merchant")
        self.client.force_login(self.a)

    def test_reading_a_broadcast_leaves_it_unread_for_others(self):
        Notification.broadcast(Notification.TYPE_MAINTENANCE, "Planned work")
        self.client.post(reverse("notifications_mark_all_read"))
        self.assertEqual((Notification.unread_count_for(self.a), Notification.unread_count_for(self.b)), (0, 1))

    def test_another_persons_notification_is_not_found(self):
        theirs = Notification.send(self.b, Notification.TYPE_APP_APPROVED, "Private")
        self.assertEqual(self.client.post(reverse("notification_open", args=[theirs.pk])).status_code, 404)
        self.assertNotContains(self.client.get(reverse("notifications_list")), "Private")

    def test_links_never_leave_the_site(self):
        for link in ("https://evil.example/x", "//evil.example", "javascript:alert(1)"):
            note = Notification.send(self.a, Notification.TYPE_APP_APPROVED, "T", link=link)
            response = self.client.post(reverse("notification_open", args=[note.pk]))
            self.assertEqual(response["Location"], reverse("notifications_list"))


class PreferredPhoneTests(TestCase):
    def test_phone_from_deals_is_only_a_suggestion(self):
        user = get_user_model().objects.create_user("pp_m", password="pw-test-123")
        assign_role(user, "merchant")
        self.client.force_login(user)
        self.client.get(reverse("new_application"), {"deal": "999999", "term": "6"})
        app = FinancingApplication.objects.get(created_by=user)
        self.assertIsNone(app.deal_id)
        self.assertEqual(self.client.session["preferred_deal"]["app"], app.pk)

    def test_unfinished_steps_are_never_woven(self):
        user = get_user_model().objects.create_user("st_m", password="pw-test-123")
        app = FinancingApplication.objects.create(
            created_by=user, customer_name="Sample A", national_id="DEMO1", customer_phone="0990000000")
        progress = application_steps(7, app)
        self.assertEqual(progress["woven"], 2)
        self.assertEqual([s["state"] for s in progress["steps"]], ["done"] + ["todo"] * 5 + ["current"])
