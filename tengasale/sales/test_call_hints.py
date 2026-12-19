"""Figures the underwriter reads to the customer on the call."""
from decimal import Decimal

from django.test import SimpleTestCase

from applications.models import FinancingApplication

from .call_hints import call_hints


class CallHintTests(SimpleTestCase):
    def test_agreed_quote_is_read_out_in_plain_words(self):
        app = FinancingApplication(calculated_deposit_amount=Decimal("45000"), calculated_total_loan=Decimal("300000"),
                                   quote_snapshot={"frequency": "daily", "installment": 1200, "installment_count": 240,
                                                   "term_months": 8, "final_installment": 900})
        hints = call_hints(app)
        self.assertEqual(hints["deposit_hint"], "Say: MWK 45,000")
        self.assertEqual(hints["payment_hint"],
                         "Say: Daily payment MWK 1,200, 240 payments over 8 months. Last payment MWK 900. "
                         "Total to pay MWK 300,000")

    def test_missing_figures_are_called_missing_not_guessed(self):
        hints = call_hints(FinancingApplication())
        self.assertEqual(hints["device_hint"], "No phone selected on this application")
        self.assertEqual(hints["deposit_hint"], "No deposit recorded on this application")
        self.assertEqual(hints["payment_hint"], "No payment plan recorded on this application")
