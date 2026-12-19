"""Brief §7: each staff role has exactly four mobile destinations, and every
destination removed from a bar stays reachable (topbar Account, HQ More)."""
import re

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from accounts.utils import assign_role

NAV = re.compile(r'<nav class="ts-mobile-role-nav[^"]*" aria-label="(\w+) mobile navigation">(.*?)</nav>', re.S)


def labels(html):
    match = NAV.search(html)
    assert match, "no role navigation rendered"
    return match.group(1), re.findall(r"<span>([^<]+)</span>", match.group(2))


class StaffNavigationTests(TestCase):
    def login(self, role):
        user = get_user_model().objects.create_user(username=f"nav-{role}", password="test-pass-123")
        assign_role(user, role)
        self.client.force_login(user)
        return user

    def test_hq_bar(self):
        self.login("hq")
        html = self.client.get(reverse("hq_dashboard")).content.decode()
        self.assertEqual(labels(html), ("HQ", ["Home", "Cases", "Portfolio", "People", "More"]))
        # Moved destinations live in More, which every HQ page renders.
        for url in (reverse("hq_products"), reverse("device_lock:hq_lock_centre"), reverse("hq_communications")):
            self.assertIn(url, html)

    def test_merchant_bar(self):
        self.login("merchant")
        html = self.client.get(reverse("merchant_dashboard")).content.decode()
        self.assertEqual(labels(html), ("Merchant", ["Home", "Deals", "Customers", "Earnings"]))
        self.assertIn('data-testid="topbar-account"', html)
        self.assertIn(reverse("profile_settings"), html)

    def test_underwriter_bar_and_earnings_reachable_from_account(self):
        self.login("underwriter")
        html = self.client.get(reverse("sales_home")).content.decode()
        self.assertEqual(labels(html), ("Underwriter", ["Queue", "My cases", "History", "Account"]))
        account = self.client.get(reverse("profile_settings")).content.decode()
        self.assertIn(reverse("sales_wallet"), account)

    def test_active_item_is_marked_for_screen_readers(self):
        self.login("hq")
        html = self.client.get(reverse("hq_portfolio")).content.decode()
        nav = NAV.search(html).group(2)
        self.assertRegex(nav, r'aria-current="page" data-testid="nav-portfolio"')

    def test_hidden_destinations_are_still_enforced_on_the_server(self):
        self.login("merchant")
        for name in ("hq_products", "hq_communications", "hq_applications"):
            self.assertIn(self.client.get(reverse(name)).status_code, (302, 403), name)
