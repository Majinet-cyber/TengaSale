"""HQ search: scoped to the person's roles, phone numbers masked, nav shows only what a role opens."""
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse

from accounts import roles
from accounts.models import RoleAssignment, StaffRole
from accounts.utils import assign_role
from applications.models import FinancingApplication


class HQSearchTests(TestCase):
    def setUp(self):
        cache.clear()
        if not StaffRole.objects.filter(name="Accountant").exists():
            roles.seed_catalogue()
        User = get_user_model()
        self.User = User
        self.hq = User.objects.create_user("search-hq", password="test-pass-123")
        assign_role(self.hq, "hq")
        merchant = User.objects.create_user("search-merchant", password="test-pass-123", first_name="Chikondi")
        assign_role(merchant, "merchant")
        self.app = FinancingApplication.objects.create(
            created_by=merchant, status="under_review", customer_name="Synthetic Banda",
            customer_phone="990870616", calculated_total_loan=Decimal("250000"))

    def test_finds_an_application_by_name_and_by_phone_with_0(self):
        self.client.force_login(self.hq)
        for q in ("Synthetic Banda", "0990870616", "+265990870616"):
            html = self.client.get(reverse("hq_search"), {"q": q}).content.decode()
            self.assertIn("Synthetic Banda", html, q)
            self.assertNotIn("990870616", html.replace(q, ""), "full phone must be masked")
            self.assertIn("•••• 616", html)

    def test_short_and_empty_queries(self):
        self.client.force_login(self.hq)
        self.assertContains(self.client.get(reverse("hq_search"), {"q": "a"}), "at least 2 characters")
        self.assertContains(self.client.get(reverse("hq_search"), {"q": "zzzz-nothing"}), 'data-testid="search-empty"')

    def test_role_holders_only_search_what_their_role_opens(self):
        accountant = self.User.objects.create_user("search-acct", password="test-pass-123")
        assign_role(accountant, "hq")
        RoleAssignment.objects.create(user=accountant, staff_role=StaffRole.objects.get(name="Accountant"))
        self.client.force_login(accountant)
        response = self.client.get(reverse("hq_search"), {"q": "Synthetic"})
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "Synthetic Banda")  # no applications or people for an accountant
        self.assertNotContains(response, "search-merchant")

    def test_merchants_cannot_use_hq_search(self):
        self.client.force_login(self.User.objects.get(username="search-merchant"))
        self.assertIn(self.client.get(reverse("hq_search"), {"q": "Synthetic"}).status_code, (302, 403))

    def test_phone_bar_shows_only_what_the_role_opens(self):
        investor = self.User.objects.create_user("search-investor", password="test-pass-123")
        assign_role(investor, "hq")
        RoleAssignment.objects.create(user=investor, staff_role=StaffRole.objects.get(name="Investor"))
        self.client.force_login(investor)
        html = self.client.get(reverse("hq_portfolio_investor_report")).content.decode()
        for hidden in ('data-testid="nav-cases"', 'data-testid="nav-people"', 'data-testid="nav-portfolio"'):
            self.assertNotIn(hidden, html)
        self.assertIn('data-testid="nav-more"', html)
