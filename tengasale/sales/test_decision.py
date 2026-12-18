"""The final review's "Before you decide" brief."""
from django.test import SimpleTestCase

from applications.models import FinancingApplication
from approvals.models import UnderwriterReview

from .decision import QUESTIONS, decision_brief


def complete_app():
    return FinancingApplication(
        id_front_image="a.jpg", id_back_image="b.jpg", customer_face_image="c.jpg", kyc_status="approved",
        customer_phone="990000001", phone_verified=True, district="Lilongwe", exact_monthly_income=200000,
        next_of_kin_1_name="Sample Kin", next_of_kin_1_phone="990000002", signature_image="s.png",
    )


def all_yes():
    return UnderwriterReview(**{field: True for field in QUESTIONS})


class DecisionBriefTests(SimpleTestCase):
    def test_nothing_outstanding_says_so_and_still_leaves_the_decision_to_the_reviewer(self):
        brief = decision_brief(complete_app(), all_yes())
        self.assertEqual(brief["tone"], "ok")
        self.assertEqual(brief["headline"], "Everything is answered and verified")
        self.assertEqual(brief["concerns"] + brief["gaps"] + brief["unanswered"] + brief["blockers"], [])

    def test_a_no_answer_is_named_in_plain_words(self):
        review = all_yes()
        review.income_confirmed = False
        brief = decision_brief(complete_app(), review)
        self.assertEqual(brief["tone"], "check")
        self.assertIn("Income confirmed", brief["concerns"])
        self.assertTrue(brief["headline"].startswith("Check 1 thing"))

    def test_missing_and_unverified_evidence_and_flags_are_listed(self):
        app = complete_app()
        app.signature_image = ""
        app.kyc_status = "not_started"
        review = all_yes()
        review.identity_info_matches = None
        brief = decision_brief(app, review, flagged=2)
        self.assertIn("Signature: not provided", brief["gaps"])
        self.assertIn("National ID and photo: not verified yet", brief["gaps"])
        self.assertIn("2 fields flagged for correction", brief["gaps"])

    def test_steps_with_no_answers_are_listed_but_guarantor_only_when_used(self):
        brief = decision_brief(complete_app(), UnderwriterReview())
        self.assertEqual(brief["unanswered"], ["Overview", "Identity", "Address", "Customer call", "Income"])
        self.assertIn("Guarantor call", decision_brief(complete_app(), UnderwriterReview(), total_steps=7)["unanswered"])

    def test_imei_mismatch_blocks(self):
        brief = decision_brief(complete_app(), all_yes(), imei_blocked=True)
        self.assertEqual(brief["tone"], "stop")
        self.assertEqual(brief["headline"], "Approval is blocked")

    def test_existing_loans_are_a_concern(self):
        exposure = {"has_exposure": True, "active_contracts": [1], "overdue_contracts": [1, 2]}
        brief = decision_brief(complete_app(), all_yes(), exposure=exposure)
        self.assertIn("Customer has 2 overdue contracts", brief["concerns"])
        exposure = {"has_exposure": True, "active_contracts": [1], "overdue_contracts": []}
        self.assertIn("Customer already has 1 active contract", decision_brief(complete_app(), all_yes(), exposure=exposure)["concerns"])
