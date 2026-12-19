"""A customer who stops paying must show as late, not current."""
from datetime import timedelta
from decimal import Decimal

from django.test import TestCase
from django.utils import timezone

from dashboard.portfolio_services import calculate_par_band, days_in_arrears
from portal.models import PaymentContract, generate_contract_number, generate_payg_number
from portal.services import refresh_days_late


def contract(due_days_ago, status="active", stale=0):
    return PaymentContract.objects.create(
        contract_number=generate_contract_number(), payg_number=generate_payg_number(),
        customer_name="Synthetic Late Customer", customer_phone="0880000000", total_amount=Decimal("100000"),
        daily_price=Decimal("1000"), term_months=3, status=status, analytics_days_late=stale,
        due_date=timezone.localdate() - timedelta(days=due_days_ago),
    )


class DaysLateTests(TestCase):
    def test_a_customer_who_never_paid_is_late_on_hq_badges(self):
        c = contract(35)
        self.assertEqual(c.analytics_days_late, 0)
        self.assertEqual(days_in_arrears(c), 35)
        self.assertEqual(calculate_par_band(c), "PAR 30+")

    def test_a_stale_snapshot_does_not_override_the_due_date(self):
        c = contract(-3, stale=20)  # due in 3 days, snapshot still says 20 late
        self.assertEqual(days_in_arrears(c), 0)

    def test_refresh_sets_every_row_from_its_due_date(self):
        late = contract(12)
        also_late = contract(12)
        current = contract(-5, stale=9)
        closed = contract(40, status="completed", stale=40)
        self.assertEqual(refresh_days_late(), 2)
        for c, expected in ((late, 12), (also_late, 12), (current, 0), (closed, 0)):
            c.refresh_from_db()
            self.assertEqual(c.analytics_days_late, expected)
