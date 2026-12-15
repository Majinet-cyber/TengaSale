"""Underwriter workspace: evidence states, case search and queue privacy."""
from types import SimpleNamespace

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.utils import assign_role
from applications.models import FinancingApplication
from approvals.models import UnderwriterReview
from core.business_hours import after_hours_notice

from .evidence import evidence, review_progress


def states(app, review):
    return {row["label"]: row["state"] for row in evidence(app, review)}


class EvidenceTests(SimpleTestCase):
    def test_nothing_provided_is_missing(self):
        self.assertEqual(set(states(FinancingApplication(), UnderwriterReview()).values()), {"missing"})

    def test_uploaded_files_alone_are_never_verified(self):
        app = FinancingApplication(id_front_image="a.jpg", id_back_image="b.jpg", customer_face_image="c.jpg")
        label = "National ID and photo"
        self.assertEqual(states(app, UnderwriterReview())[label], "unverified")
        app.kyc_status = "approved"
        self.assertEqual(states(app, UnderwriterReview())[label], "verified")

    def test_an_approved_check_without_the_photos_is_still_missing(self):
        app = FinancingApplication(kyc_status="approved")
        self.assertEqual(states(app, UnderwriterReview())["National ID and photo"], "missing")


class ReviewProgressTests(SimpleTestCase):
    def test_passing_a_step_does_not_tick_it(self):
        self.assertFalse(any(s["done"] for s in review_progress(UnderwriterReview(), 6)))
        steps = review_progress(UnderwriterReview(identity_info_matches=False), 6)
        self.assertEqual([s["label"] for s in steps if s["done"]], ["Identity"])
        self.assertEqual(len(review_progress(UnderwriterReview(), 5, 7)), 7)


class WorkspaceTests(TestCase):
    def setUp(self):
        users = get_user_model().objects
        self.me, self.other = (users.create_user(n, password="pw-test-123") for n in ("uw_a", "uw_b"))
        for user in (self.me, self.other):
            assign_role(user, "underwriter")
        self.client.force_login(self.me)

    def case(self, name, owner, status="under_review"):
        return FinancingApplication.objects.create(
            created_by=self.other, claimed_by=owner, status=status, customer_name=name, submitted_at=timezone.now())

    def test_search_finds_only_my_cases(self):
        self.case("Sample Mine", self.me)
        self.case("Sample Theirs", self.other)
        response = self.client.get(reverse("sales_applications"), {"tab": "active", "q": "sample"})
        self.assertContains(response, "Sample Mine")
        self.assertNotContains(response, "Sample Theirs")

    def test_queue_hides_the_customer_until_claimed(self):
        self.case("Sample Hidden", None, "pending_review")
        response = self.client.get(reverse("sales_applications"), {"tab": "queue", "q": "Hidden"})
        self.assertContains(response, "1 application waiting")
        self.assertNotContains(response, "Sample Hidden")

    def test_reviewers_are_not_told_to_submit_applications(self):
        sunday_night = timezone.datetime(2026, 12, 13, 22, 0, tzinfo=timezone.get_default_timezone())
        self.assertIn("submit applications", after_hours_notice(sunday_night))
        self.assertNotIn("submit applications", after_hours_notice(sunday_night, reviewer=True))

    def test_missing_income_is_not_called_high_risk(self):
        app = self.case("Sample Income", self.me)
        for name in ("sales_income_check", "sales_review_summary"):
            response = self.client.get(reverse(name, args=[app.pk]))
            self.assertContains(response, "missing")
            self.assertNotContains(response, "Reject Risk")
