from types import SimpleNamespace
from unittest import TestCase

from .review_progress import STAGES, next_review_stage


class ResumeReviewTests(TestCase):
    def test_unstarted_or_reassigned_review_returns_to_overview(self):
        case = SimpleNamespace(claimed_by_id=11)
        self.assertEqual(next_review_stage(case)[0], "sales_review_summary")
        case.underwriter_review = SimpleNamespace(underwriter_id=12, summary_clear=True)
        self.assertEqual(next_review_stage(case)[0], "sales_review_summary")

    def test_unanswered_items_and_explicit_no_are_distinct(self):
        review = SimpleNamespace(underwriter_id=11)
        case = SimpleNamespace(claimed_by_id=11, underwriter_review=review)
        for route, _, fields in STAGES:
            self.assertEqual(next_review_stage(case)[0], route)
            for field in fields:
                self.assertEqual(next_review_stage(case)[0], route)
                setattr(review, field, False)
        self.assertEqual(next_review_stage(case)[0], "sales_final_review")
