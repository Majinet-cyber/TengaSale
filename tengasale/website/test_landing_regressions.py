"""Regression locks for the dark public landing page.

These guard the corrections the owner asked for (Dec 2026) so they cannot
silently regress: purpose-led hero with equal phone and solar actions, a real
"Why Tenga" section with sourced facts, solar as a live enquiry (never "coming
soon"), the fixed itel / TECNO / Samsung brand row, an automatic one-control
lock demo, an automatic sourced regional map, readable dark disclosures, and
phone cards whose rows line up. Rendered-page checks use synthetic offers only.
"""
import re
from decimal import Decimal
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core import mail
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

BASE = Path(settings.BASE_DIR)


def read(rel):
    return (BASE / rel).read_text(encoding="utf-8")


class LandingSourceLocks(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.template = read("templates/website/landing.html")
        cls.script = read("static/js/tenga-landing-v4.js")
        cls.styles = read("static/css/tenga-landing-v4.css")
        cls.map_svg = read("templates/website/partials/region_map.svg")
        cls.phone = read("templates/website/partials/paygo_phone.html")

    # --- theme / header ---------------------------------------------------
    def test_every_landing_rule_is_scoped_to_the_dark_landing(self):
        rules = re.findall(r"(?m)^([^@/\s}][^{]*)\{", self.styles)
        def selectors(rule):  # split on top-level commas only, not those inside :is()/:has()
            depth, part, out = 0, "", []
            for ch in rule:
                depth += ch == "("
                depth -= ch == ")"
                if ch == "," and depth == 0:
                    out.append(part)
                    part = ""
                else:
                    part += ch
            return out + [part]
        scoped = (".tl-dark", "body.tl-dark", "html:has(body.tl-dark)", ".tl-reduced .tl-dark")
        unscoped = [r.strip() for r in rules if not r.strip().startswith(("from", "to", "0%", "100%")) and not all(
            part.strip().startswith(scoped) for part in selectors(r))]
        self.assertEqual(unscoped, [], "landing CSS must never restyle staff or payment pages")

    def test_header_has_why_tenga_and_one_payment_destination(self):
        header = self.template[self.template.index('<header class="site-header"'):self.template.index("</header>")]
        self.assertIn('<a href="#why">Why Tenga</a>', header)
        self.assertIn('<a href="#solar">Solar</a>', header)
        self.assertEqual(header.count("portal_search"), 1)

    # --- hero + why -------------------------------------------------------
    def test_landing_has_no_patterned_dividers_or_card_edges(self):
        self.assertNotIn("weave-band", self.template)
        self.assertNotIn("tenga-weave.svg", self.styles)

    def test_hero_purpose_and_equal_phone_and_solar_actions(self):
        self.assertIn("Phones and power, paid over time.", self.template)
        # Why Tenga brief: keep the offer, give it a human reason on the next line.
        self.assertIn("Phones and power, paid over time.", self.template)
        self.assertIn("Take orders on your phone. Study after sunset. Pay for a smartphone or solar home system in instalments with mobile money.", self.template)
        self.assertLess(self.template.index('id="heroTitle"'), self.template.index('data-testid="hero-purpose"'))
        self.assertIn('class="button button-primary button-large" href="#phones" data-testid="hero-explore-phones">Explore phones', self.template)
        self.assertIn('class="button button-solar button-large" href="#solar" data-testid="hero-explore-solar">Explore solar', self.template)

    def test_why_tenga_sits_right_after_the_hero_and_is_brief(self):
        hero = self.template.index('class="hero section-dark"')
        why = self.template.index('id="why"')
        phones = self.template.index('id="phones"')
        self.assertTrue(hero < why < phones)
        self.assertIn("What good is a signal without a phone?", self.template)
        self.assertIn("School notes, health advice and banking are moving online. A smartphone can cost months of pay. Without electricity at home, even keeping it charged is a challenge.", self.template)
        self.assertIn("With Tenga, you can pay in instalments for a phone to get online or a solar kit to charge it and light your home.", self.template)
        self.assertNotIn("pay-packet", self.template, "the repeated salary boxes were removed")
        # Visible by default (not collapsed, not hidden) and reachable from desktop and mobile nav.
        section = self.template[why:phones]
        self.assertNotIn(" hidden", section.split(">", 1)[0])
        self.assertNotIn("<details", section)
        nav = self.template[self.template.index('id="navLinks"'):self.template.index('class="nav-actions"')]
        self.assertIn('<a href="#why">Why Tenga</a>', nav)
        # Unsupported precise claims stay out unless a dated Malawi source is added.
        self.assertNotIn("twice monthly earnings", self.template)

    # --- solar ------------------------------------------------------------
    def test_solar_is_live_enquiry_never_coming_soon(self):
        everything = " ".join([self.template, self.script, read("website/views.py"), read("website/forms.py")]).lower()
        for retired in ("coming soon", "coming next", "will launch", "tell me when solar"):
            self.assertNotIn(retired, everything)
        self.assertIn("Light after sunset. Power for your phone.", self.template)
        self.assertIn('data-support-category="solar_quote"', self.template)
        self.assertIn("Request a solar quote", self.template)

    def test_no_cartoon_solar_illustration(self):
        self.assertNotIn("solar_home_system.svg", self.template)
        self.assertFalse((BASE / "templates/website/partials/solar_home_system.svg").exists())

    def test_solar_card_and_section_are_never_blank(self):
        # Reported defect (2026-12-15): the top half of the hero solar card was empty.
        self.assertEqual(self.template.count('{% include "website/partials/solar_day.svg" with uid='), 2)
        self.assertIn('uid="heroSun"', self.template)
        self.assertIn('uid="stageSun"', self.template)
        scene = read("templates/website/partials/solar_day.svg")
        self.assertIn('aria-hidden="true"', scene)
        self.assertNotIn('id="day"', scene, "gradient ids must be unique per include")
        for use in ("Lights", "Phone charging", "Radio", "TV", "Fan", "Small business"):
            self.assertIn(f'input[value="{use}"]:checked', self.styles)
            self.assertIn(f'value="{use}"', self.template)
        self.assertIn("prefers-reduced-motion: no-preference", self.styles)

    # --- catalogue --------------------------------------------------------
    def test_brand_row_is_always_rendered_with_backplates(self):
        self.assertIn('data-testid="brand-row"', self.template)
        self.assertIn("All phones", self.template)
        self.assertIn('class="brand-plate"', self.template)
        self.assertIn('id="brandEmpty"', self.template)
        self.assertIn("Ask about ${label}", self.script)
        brand_row = self.template[self.template.index('data-testid="brand-row"'):self.template.index("{% endfor %}", self.template.index('data-testid="brand-row"'))]
        self.assertNotIn("{% if public_phone_offers %}", brand_row)

    def test_cards_share_rows_and_columns_follow_container_width(self):
        self.assertIn("grid-template-rows: subgrid", self.styles)
        self.assertIn("container-type: inline-size", self.styles)
        self.assertIn("@container catalogue (min-width: 600px)", self.styles)
        self.assertIn("repeat(2, minmax(0, 1fr))", self.styles)
        for row in ("Deposit today", "Payments", "Duration", "Total payable"):
            self.assertIn(f"<dt>{row}</dt>", self.script)
        self.assertIn("Number.isFinite(phone.deposit)", self.script, "a zero deposit is valid")
        self.assertNotIn("Number(phone.deposit) > 0", self.script)

    def test_phone_cards_label_the_regular_payment_by_frequency(self):
        for frequency in ("daily", "weekly", "monthly"):
            self.assertIn(f'{frequency}: "{frequency.title()} payment"', self.script)
        self.assertIn("PAYMENT_LABEL[phone.frequency]", self.script)
        self.assertIn('<dt>${paymentLabel}</dt><dd data-testid="phone-installment">${money(phone.installment)}</dd>', self.script)
        for retired in ("Each payment", "Final payment", "last one", "phone.final_installment"):
            self.assertNotIn(retired, self.script)

    def test_selected_offer_keeps_stable_identifiers(self):
        self.assertIn('url.searchParams.set("offer", phone.id)', self.script)
        self.assertIn('url.searchParams.set("v", phone.version)', self.script)

    # --- lock demo ---------------------------------------------------------
    def test_demo_is_automatic_with_a_single_pause_control(self):
        self.assertIn('<h2 id="protectionTitle">How access works</h2>', self.template)
        self.assertIn("Access returns after payment and device confirmation.", self.template)
        # Reported defect: "Demo" wording in rendered copy, badges and accessible names.
        for retired in ("Demo only", "demo shortens", "Need to pay for real", "phone demo", "Animated demo", "<span>Demo</span>"):
            self.assertNotIn(retired, self.template + self.phone + self.script)
        self.assertEqual(self.template.count('data-testid="access-make-payment"'), 1)
        self.assertEqual(self.template.count('id="simPause"'), 1)
        for retired in ("lockButton", "simToggle", "simReplay", "Simulate payment", "Next step", "Replay"):
            self.assertNotIn(retired, self.template)
        self.assertEqual(self.phone.count('class="glass"'), 1)
        for testid in ("on-device-lock-reminder", "unlocked-phone-content"):
            self.assertIn(f'data-testid="{testid}"', self.phone)
        for needle in ("IntersectionObserver", "document.hidden", "sessionStorage", "prefers-reduced-motion", "requestAnimationFrame", "const CYCLE = 16"):
            self.assertIn(needle, self.script)

    def test_motion_code_never_touches_the_network(self):
        start = self.script.index("Shared motion timebase")
        end = self.script.index("Solar quote: carry")
        motion = self.script[start:end]
        for forbidden in ("fetch(", "XMLHttpRequest", "sendBeacon", "WebSocket", ".submit("):
            self.assertNotIn(forbidden, motion)
        self.assertNotRegex(motion, r"\bPIN\b|(?i:password)|(?i:mobile.?money.?pin)")

    # --- map ---------------------------------------------------------------
    def test_map_tours_automatically_with_sourced_figures(self):
        self.assertIn("The need across the region", self.template)
        self.assertIn('{% include "website/partials/region_map.svg" %}', self.template)
        self.assertEqual(self.template.count('id="mapPause"'), 1)
        self.assertIn("const STOP = 6.5", self.script)
        self.assertNotIn('id="marketTour"', self.template)
        for code, key in (("MWI", "malawi"), ("ZMB", "zambia"), ("ZWE", "zimbabwe"), ("KEN", "kenya")):
            self.assertIn(f'id="land-{code}" class="market-country market-country--{key}"', self.map_svg)
        self.assertIn("{% for m in markets %}", self.map_svg, "all four names are always drawn")
        self.assertNotIn("base64", self.map_svg)

    def test_map_shows_the_whole_of_africa_uncropped(self):
        from website.views import MARKETS, MAP_LAT0, MAP_LON0, MAP_SCALE
        self.assertIn('viewBox="0 0 553 522"', self.map_svg)
        # North, west, east and south edges of the continent are all drawn.
        for code in ("MAR", "EGY", "SEN", "SOM", "ZAF", "MDG"):
            self.assertIn(f'id="land-{code}"', self.map_svg)
        # Cape Agulhas (-34.8) and Cap Bon (37.1) fall inside the frame.
        self.assertLess((MAP_LAT0 - -34.8) * MAP_SCALE, 522)
        self.assertGreater((MAP_LAT0 - 37.1) * MAP_SCALE, 0)
        for m in MARKETS:
            self.assertTrue(0 < m["x"] < 553 and 0 < m["y"] < 522, m["key"])
            self.assertTrue(0 < m["label_x"] < 553 and 0 < m["label_y"] < 522, m["key"])

    # --- readability -------------------------------------------------------
    def test_disclosures_are_dark_with_one_icon(self):
        self.assertIn(".tl-dark .faq-item summary:hover, .tl-dark .faq-item[open] summary { background: #18203a; color: var(--text); }", self.styles)
        self.assertIn("background: none;", self.styles)
        self.assertNotIn('content: "+"', self.styles)
        self.assertIn("::placeholder", self.styles)


class LandingRenderedLocks(TestCase):
    """The rendered page, with synthetic offers in the database."""

    @classmethod
    def setUpTestData(cls):
        from deals.models import DeviceBrand, DeviceDeal

        cls.user = get_user_model().objects.create_user("landing_hq", password="x-Synthetic-1")
        for name in ("Tecno", "Samsung", "Itel"):
            DeviceBrand.objects.get_or_create(name=name)

    def get(self, **params):
        return self.client.get(reverse("website_landing"), params)

    def test_brand_row_shows_itel_tecno_samsung_even_without_itel_stock(self):
        response = self.get()
        html = response.content.decode()
        for key in ("itel", "tecno", "samsung"):
            self.assertIn(f'data-testid="brand-chip-{key}"', html)
        self.assertLess(html.index("brand-chip-itel"), html.index("brand-chip-tecno"))
        self.assertLess(html.index("brand-chip-tecno"), html.index("brand-chip-samsung"))
        self.assertNotIn("Coming soon", html)

    def test_markets_carry_world_bank_2024_values(self):
        markets = {m["key"]: m for m in self.get().context["markets"]}
        self.assertEqual([m for m in markets], ["malawi", "zambia", "zimbabwe", "kenya"])
        expected = {"malawi": (19, 15.6, 84.4), "zambia": (17, 53.6, 46.4), "zimbabwe": (42, 62.0, 38.0), "kenya": (35, 77.0, 23.0)}
        for key, (net, el, without) in expected.items():
            self.assertEqual((markets[key]["internet"], markets[key]["electricity"], markets[key]["without_electricity"]), (net, el, without))
            self.assertEqual(markets[key]["year"], 2024)
            self.assertTrue(markets[key]["source"].startswith("https://data.worldbank.org/"))

    def test_why_facts_have_their_sources(self):
        html = self.get().content.decode()
        self.assertIn("About 4 in 5", html)
        self.assertIn("About 1 in 4", html)
        self.assertIn("25.9%", html)
        self.assertIn(">GSMA, 2026</a>", html)
        self.assertIn(">World Bank, May 2026</a>", html)
        self.assertNotIn("Most Malawians", html)
        self.assertIn("gsma.com/newsroom/press-release/80-of-malawians", html)
        self.assertIn("worldbank.org/en/news/feature/2026/05/13", html)
        self.assertNotIn("80% own no phone", html)

    def test_deep_links_render_their_sections(self):
        html = self.get().content.decode()
        for anchor in ('id="phones"', 'id="solar"', 'id="why"', 'id="map"', 'id="support"'):
            self.assertIn(anchor, html)

    @override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
                       TENGA_SUPPORT_EMAIL_DELIVERY_ENABLED=True, TENGA_SOLAR_ENQUIRY_EMAIL="solar@example.test")
    def test_solar_quote_goes_to_the_solar_inbox_and_requires_a_phone(self):
        url = reverse("website_contact")
        data = {"full_name": "Synthetic Person", "email": "person@example.test", "category": "solar_quote",
                "subject": "Solar home system quote", "message": "I would like to power: Lights.", "consent": "on"}
        missing_phone = self.client.post(url, data)
        self.assertEqual(len(mail.outbox), 0)
        self.assertIn(missing_phone.status_code, (200, 400))
        data["phone"] = "0999000111"
        self.client.post(url, data)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["solar@example.test"])
        self.assertIn("Solar home system quote", mail.outbox[0].subject)
