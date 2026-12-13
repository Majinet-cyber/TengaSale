"""Reviewer assignment: claim-next and fair offers share the same rules."""

from datetime import timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.utils import assign_role
from applications.models import FinancingApplication, ReviewOffer
from core.models import QueueRule
from sales import assignment


def make_uw(name):
    u = get_user_model().objects.create_user(name, password="pw-test-123")
    assign_role(u, "underwriter")
    return u


class AssignmentTestBase(TestCase):
    def setUp(self):
        self.rule = QueueRule.for_country("MW")
        self.rule.cooldown_minutes = 0
        self.rule.max_active_applications = 2
        self.rule.save()
        self.merchant = get_user_model().objects.create_user("asg_merchant", password="pw-test-123")
        self.a = make_uw("uw_a")
        self.b = make_uw("uw_b")

    def case(self, minutes_ago=10):
        return FinancingApplication.objects.create(
            created_by=self.merchant, status="pending_review",
            submitted_at=timezone.now() - timedelta(minutes=minutes_ago),
        )


class ClaimNextTests(AssignmentTestBase):
    def test_oldest_first_and_only_one_reviewer_gets_it(self):
        old, new = self.case(30), self.case(5)
        got_a, _ = assignment.claim_next(self.a)
        got_b, _ = assignment.claim_next(self.b)
        self.assertEqual(got_a, old)
        self.assertEqual(got_b, new)
        got_c, reason = assignment.claim_next(self.a)
        self.assertIsNone(got_c)
        self.assertEqual(reason, "empty")

    def test_active_limit_rechecked_inside_transaction(self):
        for _ in range(3):
            self.case()
        assignment.claim_next(self.a)
        assignment.claim_next(self.a)
        app, reason = assignment.claim_next(self.a)
        self.assertIsNone(app)
        self.assertEqual(reason, "at_capacity")

    def test_cooldown_uses_configured_minutes(self):
        self.rule.cooldown_minutes = 5
        self.rule.save()
        self.case(); self.case()
        assignment.claim_next(self.a)
        app, reason = assignment.claim_next(self.a)
        self.assertEqual(reason, "cooldown")
        state = assignment.queue_state(self.a)
        self.assertEqual(state["state"], "cooldown")
        self.assertIn("next_available_at", state)

    def test_view_double_post_claims_once(self):
        self.case(); self.case()
        self.client.force_login(self.a)
        self.rule.cooldown_minutes = 5
        self.rule.save()
        self.client.post(reverse("sales_claim_next"))
        self.client.post(reverse("sales_claim_next"))
        self.assertEqual(FinancingApplication.objects.filter(claimed_by=self.a).count(), 1)


@override_settings(REVIEW_ASSIGNMENT_STRATEGY="fair_offer", REVIEW_OFFER_SECONDS=60)
class FairOfferTests(AssignmentTestBase):
    def go_online(self, *users):
        for u in users:
            assignment.set_available(u, True)

    def test_one_offer_owner_and_atomic_start(self):
        app = self.case()
        self.go_online(self.a, self.b)
        assignment.dispatch()
        offers = ReviewOffer.objects.filter(status="offered")
        self.assertEqual(offers.count(), 1)
        offer = offers.get()
        owner = offer.reviewer
        other = self.b if owner == self.a else self.a
        # The other reviewer cannot start it, however fast they tap.
        self.assertEqual(assignment.start_offer(other, offer.pk), (None, "not_yours"))
        got, reason = assignment.start_offer(owner, offer.pk)
        self.assertEqual((got, reason), (app, "ok"))
        # A second tap returns the same case and creates nothing new.
        self.assertEqual(assignment.start_offer(owner, offer.pk), (app, "ok"))
        app.refresh_from_db()
        self.assertEqual(app.claimed_by, owner)

    def test_expired_offer_requeues_to_next_reviewer(self):
        app = self.case()
        self.go_online(self.a)
        assignment.dispatch()
        offer = ReviewOffer.objects.get(status="offered")
        later = timezone.now() + timedelta(seconds=61)
        with mock.patch("django.utils.timezone.now", return_value=later):
            self.assertEqual(assignment.start_offer(self.a, offer.pk), (None, "expired"))
            assignment.set_available(self.b, True)
            assignment.dispatch()
        new_offer = ReviewOffer.objects.get(status="offered")
        self.assertEqual(new_offer.application, app)
        app.refresh_from_db()
        self.assertIsNone(app.claimed_by)

    def test_claim_next_cannot_steal_offered_case(self):
        self.case()
        self.go_online(self.a)
        assignment.dispatch()
        app, reason = assignment.claim_next(self.b)
        self.assertIsNone(app)
        self.assertEqual(reason, "empty")

    def test_pause_withdraws_unstarted_offer(self):
        self.case()
        self.go_online(self.a)
        assignment.dispatch()
        assignment.set_available(self.a, False)
        self.assertFalse(ReviewOffer.objects.filter(status="offered").exists())
        self.assertEqual(assignment.queue_state(self.a)["state"], "paused")

    def test_stale_heartbeat_not_offered_but_active_case_kept(self):
        self.case(); self.case()
        self.go_online(self.a)
        assignment.dispatch()
        offer = ReviewOffer.objects.get(status="offered")
        app, _ = assignment.start_offer(self.a, offer.pk)
        later = timezone.now() + timedelta(minutes=10)
        with mock.patch("django.utils.timezone.now", return_value=later):
            assignment.dispatch()
        self.assertFalse(ReviewOffer.objects.filter(status="offered").exists())
        app.refresh_from_db()
        self.assertEqual(app.claimed_by, self.a)  # a disconnect never takes an active case away

    def test_state_endpoint_reports_offer_with_server_expiry(self):
        self.case()
        self.client.force_login(self.a)
        self.client.post(reverse("sales_set_availability"), {"available": "1"})
        data = self.client.post(reverse("sales_heartbeat")).json()
        self.assertEqual(data["state"], "offered")
        self.assertIn("offer_expires_at", data)
        r = self.client.post(reverse("sales_start_offer", args=[data["offer_id"]]))
        self.assertEqual(r.status_code, 302)
        self.assertTrue(FinancingApplication.objects.filter(claimed_by=self.a).exists())

    def test_claim_endpoint_disabled_in_fair_mode(self):
        self.case()
        self.client.force_login(self.a)
        self.client.post(reverse("sales_claim_next"))
        self.assertFalse(FinancingApplication.objects.filter(claimed_by=self.a).exists())


@override_settings(REVIEW_ASSIGNMENT_STRATEGY="fair_offer", REVIEW_OFFER_SECONDS=60)
class OfferCardTests(AssignmentTestBase):
    def test_home_shows_one_real_state(self):
        self.client.force_login(self.a)
        html = self.client.get(reverse("sales_home")).content.decode()
        self.assertIn("You're paused", html.replace("&#x27;", "'"))
        self.assertNotIn('data-claim-next-form', html)
        self.client.post(reverse("sales_set_availability"), {"available": "1"})
        self.case()
        html = self.client.get(reverse("sales_home")).content.decode()
        self.assertIn('data-testid="start-review-btn"', html)
        self.assertIn("data-expires=", html)


class ClaimModeHomeTests(AssignmentTestBase):
    def test_claim_mode_keeps_existing_card(self):
        self.client.force_login(self.a)
        html = self.client.get(reverse("sales_home")).content.decode()
        self.assertIn("data-claim-next-form", html)
