from collections import defaultdict

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from core import hq_nav


class HQNavTests(TestCase):
    def everything(self):
        return defaultdict(lambda: True)

    def test_all_nine_sections_resolve(self):
        self.assertEqual([s["label"] for s in hq_nav.build("hq_dashboard", self.everything())],
                         ["Overview", "Tenga Beam", "Credit", "Portfolio", "Finance", "People", "Devices", "Integrations", "Settings"])

    def test_a_child_page_opens_its_section_only(self):
        nav = {s["key"]: s for s in hq_nav.build("hq_commission_plans", self.everything())}
        self.assertTrue(nav["finance"]["active"])
        self.assertEqual([p["label"] for p in nav["finance"]["pages"] if p["active"]], ["Commission plans"])
        self.assertEqual([k for k, s in nav.items() if s["pages"]], ["finance"])

    def test_sections_and_pages_follow_permissions(self):
        can = defaultdict(bool, {"payments": True})
        nav = hq_nav.build("hq_reconciliation", can)
        self.assertEqual([s["key"] for s in nav], ["finance"])
        self.assertEqual([p["label"] for p in nav[0]["pages"]], ["Collections", "Stock and cash"])

    def test_page_names_are_unique(self):
        names = [n for _k, _l, _i, pages, others in hq_nav.SECTIONS for n in [p[1] for p in pages] + list(others)]
        self.assertEqual(len(names), len(set(names)))

    def test_the_rail_marks_the_open_page(self):
        self.client.force_login(get_user_model().objects.create_superuser("nav-admin", "n@example.invalid", "test-pass-123"))
        session = self.client.session
        session["tenga_mfa_ok"] = True
        session.save()
        html = self.client.get(reverse("hq_auto_approval")).content.decode()
        self.assertIn('data-testid="rail-integrations"', html)
        self.assertIn(f'href="{reverse("hq_auto_approval")}" aria-current="page"', html)
