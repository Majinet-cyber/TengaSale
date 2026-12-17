from decimal import Decimal
from io import StringIO
from importlib import import_module

from django.contrib import admin
from django.contrib.staticfiles import finders
from django.contrib.auth import get_user_model
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from accounts.utils import assign_role
from .models import DeviceBrand, DeviceDeal
from .brand_utils import brand_logo_path, canonical_brand, get_brand_logo


class BrandLogoResolverTests(SimpleTestCase):
    def test_known_brand_aliases_resolve_centrally(self):
        cases = {
            "TECNO": "img/brands/tecno.svg",
            "Tecno Mobile": "img/brands/tecno.svg",
            "Redmi by Xiaomi": "img/brands/redmi.svg",
            "Xiaomi Redmi": "img/brands/redmi.svg",
            "iTel": "img/brands/itel.svg",
            "Samsung Mobile": "img/brands/samsung.svg",
            "Airtel Money": "img/brands/airtel.svg",
        }
        for brand, path in cases.items():
            with self.subTest(brand=brand):
                self.assertEqual(brand_logo_path(brand), path)
                self.assertIn(path, get_brand_logo(brand))

    def test_unknown_brand_falls_back_without_broken_image(self):
        self.assertEqual(canonical_brand("Unlisted Phone Co"), "Unlisted Phone Co")
        self.assertEqual(brand_logo_path("Unlisted Phone Co"), "")
        self.assertEqual(get_brand_logo("Unlisted Phone Co"), "")

    def test_all_imported_svg_logos_are_discoverable_and_safe(self):
        for name in ("tecno", "redmi", "itel", "samsung", "airtel"):
            relative_path = f"img/brands/{name}.svg"
            located = finders.find(relative_path)
            self.assertIsNotNone(located)
            with open(located, encoding="utf-8") as logo_file:
                content = logo_file.read().lower()
            self.assertIn("<svg", content)
            self.assertNotIn("<html", content)
            self.assertNotIn("<script", content)
            self.assertNotIn('href="http', content)


class DealUrlTests(TestCase):
    def test_all_deals_url_name_resolves(self):
        self.assertEqual(reverse("all_deals"), "/deals/")


class AllDealsPageTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="merchant", password="test-pass-123")
        assign_role(self.user, "merchant")
        self.client.login(username="merchant", password="test-pass-123")
        call_command("seed_tengasale", verbosity=0)
        self.publish_seeded_offers()

    @staticmethod
    def publish_seeded_offers():
        # The seed creates drafts; merchants only see offers HQ has published.
        DeviceDeal.objects.update(publication_status=DeviceDeal.STATUS_PUBLISHED, is_active=True)

    def test_all_deals_page_loads_as_guided_selector(self):
        response = self.client.get(reverse("all_deals"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Choose your new smartphone")
        self.assertContains(response, "Compare cash price, deposit, repayments, and early settlement options")
        # Brand names are normalised in the view: "TECNO"→"Tecno", "itel"→"Itel", "Redmi"→"Redmi/Xiaomi"
        for brand_name in ["Tecno", "Itel", "Redmi/Xiaomi"]:
            self.assertContains(response, f'data-brand="{brand_name}"')
        self.assertContains(response, 'aria-label="View ')
        self.assertContains(response, 'aria-label="Phone models"')
        self.assertContains(response, "RAM and storage")
        self.assertContains(response, "Start with this phone")
        self.assertContains(response, "Compare phones")
        for field in ("deposit", "payment-label", "installment", "count", "week", "month", "total", "cash", "saving"):
            self.assertContains(response, f'data-s="{field}"')
        self.assertNotContains(response, 'data-s="final-row"')
        self.assertNotContains(response, "Last payment")
        script = (settings.BASE_DIR / "static/js/tenga-deals.js").read_text(encoding="utf-8")
        for label in ("Daily payment", "Weekly payment", "Monthly payment"):
            self.assertIn(label, script)
        for retired in ("Each payment", "Final payment", "p.count - 1", "p.final"):
            self.assertNotIn(retired, script)
        # Plan lengths are HQ-published per deal (term_discounts); seeded offers are 12-month only.
        for option in response.context["deal_options"]:
            self.assertEqual([plan["term"] for plan in option["plans"]], [12])
            self.assertTrue(option["brand_logo_url"])
        self.assertEqual(settings.TENGA_WHATSAPP_NUMBER, "")
        self.assertNotContains(response, 'class="icon-button whatsapp-button"')
        self.assertContains(response, "notification-button")
        self.assertContains(response, "logout-button")

    def test_seeded_deals_render_in_page_data(self):
        call_command("seed_tengasale", verbosity=0)
        self.publish_seeded_offers()
        # HQ publishes shorter plans explicitly; nothing is assumed.
        DeviceDeal.objects.update(term_discounts={"3": "25", "6": "15", "12": "0"})

        response = self.client.get(reverse("all_deals"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "all-deals-data")
        self.assertContains(response, "deposit_percent")
        self.assertContains(response, "default_cash_price")
        self.assertContains(response, "brand_logo_url")
        # Every plan on the page is the quote engine's own answer.
        from deals.quote import plan_options

        option = response.context["deal_options"][0]
        quotes = plan_options(DeviceDeal.objects.get(pk=option["id"]))
        self.assertEqual([p["term"] for p in option["plans"]], [3, 6, 12])
        self.assertEqual([(p["total"], p["deposit"], p["installment"], p["saving"]) for p in option["plans"]],
                         [(str(q.total_payable), str(q.deposit), str(q.installment), str(q.term_saving)) for q in quotes])

    def test_every_storage_variant_is_offered(self):
        # Defect: a model with several variants always opened the first one.
        deal = DeviceDeal.objects.filter(brand__is_active=True).first()
        other = DeviceDeal.objects.get(pk=deal.pk)
        other.pk, other.specs = None, "12GB RAM / 512GB storage"
        other.save()
        DeviceDeal.objects.update(publication_status=DeviceDeal.STATUS_PUBLISHED, is_active=True)
        options = self.client.get(reverse("all_deals")).context["deal_options"]
        self.assertEqual(len([o for o in options if o["model_name"] == deal.model_name and o["brand"] == options[0]["brand"] or o["id"] in (deal.pk, other.pk)]) >= 2, True)
        script = (settings.BASE_DIR / "static/js/tenga-deals.js").read_text(encoding="utf-8")
        self.assertIn("state.model.offers.map", script)
        self.assertNotIn("loan_multiplier", script)

    def test_range_price_is_quoted_and_bounded_by_the_server(self):
        deal = DeviceDeal.objects.filter(brand__is_active=True).first()
        DeviceDeal.objects.filter(pk=deal.pk).update(min_cash_price=Decimal("300000"), max_cash_price=Decimal("400000"),
                                                     default_cash_price=Decimal("350000"), cash_price=Decimal("350000"))
        url = reverse("deal_plans", args=[deal.pk])
        self.assertEqual(self.client.get(url, {"price": "320000"}).json()["plans"][0]["cash"], "320000.00")
        self.assertEqual(self.client.get(url, {"price": "1"}).status_code, 400)
        self.assertEqual(self.client.get(reverse("deal_plans", args=[999999])).status_code, 404)

    def test_infinix_is_not_visible_in_guided_brand_cards(self):
        infinix = DeviceBrand.objects.create(name="Infinix")
        DeviceDeal.objects.create(
            brand=infinix,
            model_name="Hot 40",
            specs="8+128",
            min_cash_price=Decimal("300000.00"),
            max_cash_price=Decimal("360000.00"),
            default_cash_price=Decimal("330000.00"),
            cash_price=Decimal("330000.00"),
            deposit_percent=Decimal("13.00"),
            loan_multiplier=Decimal("2.50"),
            term_months=12,
            total_12_month_price=Decimal("825000.00"),
        )

        response = self.client.get(reverse("all_deals"))

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'data-brand="Infinix"')
        self.assertNotContains(response, "Photo failed to load")


class DealAdminImportTests(TestCase):
    def test_importing_deals_admin_does_not_create_model_conflicts(self):
        admin_module = import_module("deals.admin")

        self.assertIs(admin_module.DeviceBrand, DeviceBrand)
        self.assertIs(admin_module.DeviceDeal, DeviceDeal)

    def test_device_models_are_registered_in_admin(self):
        self.assertIn(DeviceBrand, admin.site._registry)
        self.assertIn(DeviceDeal, admin.site._registry)


class DeviceDealModelTests(TestCase):
    def make_deal(self, **overrides):
        brand = overrides.pop("brand", None) or DeviceBrand.objects.filter(name="TECNO").first()
        if brand is None:
            brand = DeviceBrand.objects.create(name="TECNO")
        data = {
            "brand": brand,
            "model_name": "Pop 10C",
            "specs": "2+64",
            "min_cash_price": Decimal("320000.00"),
            "max_cash_price": Decimal("380000.00"),
            "default_cash_price": Decimal("350000.00"),
            "cash_price": Decimal("350000.00"),
            "deposit_percent": Decimal("13.00"),
            "loan_multiplier": Decimal("2.50"),
            "term_months": 12,
            "total_12_month_price": Decimal("875000.00"),
        }
        data.update(overrides)
        return DeviceDeal(**data)

    def test_device_brand_can_be_created(self):
        brand = DeviceBrand.objects.create(name="Tenga")

        self.assertEqual(str(brand), "Tenga")

    def test_deposit_percent_below_13_is_invalid(self):
        deal = self.make_deal(deposit_percent=Decimal("12.99"))

        with self.assertRaises(ValidationError):
            deal.full_clean()

    def test_deposit_percent_above_16_is_invalid(self):
        deal = self.make_deal(deposit_percent=Decimal("16.01"))

        with self.assertRaises(ValidationError):
            deal.full_clean()

    def test_deposit_percent_13_and_16_are_valid(self):
        for percent in [Decimal("13.00"), Decimal("16.00")]:
            deal = self.make_deal(deposit_percent=percent)
            deal.full_clean()

    def test_default_cash_price_must_be_between_min_and_max(self):
        deal = self.make_deal(default_cash_price=Decimal("390000.00"))

        with self.assertRaises(ValidationError):
            deal.full_clean()

    def test_device_deal_calculates_prices_from_selected_cash_price(self):
        deal = self.make_deal()

        selected_cash_price = Decimal("400000.00")

        self.assertEqual(deal.calculated_total_loan(selected_cash_price), Decimal("1000000.00"))
        self.assertEqual(deal.calculated_deposit(selected_cash_price), Decimal("130000.00"))
        self.assertEqual(deal.calculated_monthly_payment(selected_cash_price), Decimal("83333.33"))
        self.assertEqual(deal.calculated_daily_payment(selected_cash_price), Decimal("2777.78"))
        self.assertEqual(deal.calculated_6_month_total(selected_cash_price), Decimal("850000.00"))
        self.assertEqual(deal.calculated_6_month_monthly(selected_cash_price), Decimal("141666.67"))
        self.assertEqual(deal.calculated_6_month_daily(selected_cash_price), Decimal("4722.22"))
        self.assertEqual(deal.calculated_3_month_total(selected_cash_price), Decimal("750000.00"))
        self.assertEqual(deal.calculated_3_month_monthly(selected_cash_price), Decimal("250000.00"))
        self.assertEqual(deal.calculated_3_month_daily(selected_cash_price), Decimal("8333.33"))


class SeedTengaSaleCommandTests(TestCase):
    def test_seed_tengasale_creates_required_brands_and_deals(self):
        call_command("seed_tengasale")

        for brand_name in ["TECNO", "itel", "Redmi/Xiaomi"]:
            brand = DeviceBrand.objects.get(name=brand_name)
            self.assertTrue(DeviceDeal.objects.filter(brand=brand).exists())

    def test_seed_tengasale_is_idempotent(self):
        call_command("seed_tengasale")
        first_brand_count = DeviceBrand.objects.count()
        first_deal_count = DeviceDeal.objects.count()

        call_command("seed_tengasale")

        self.assertEqual(DeviceBrand.objects.count(), first_brand_count)
        self.assertEqual(DeviceDeal.objects.count(), first_deal_count)


class SeedDeviceCatalogCommandTests(TestCase):
    def test_dry_run_does_not_create_catalog_records(self):
        out = StringIO()

        call_command("seed_device_catalog", "--dry-run", stdout=out)

        self.assertEqual(DeviceDeal.objects.filter(catalog_source="seed_device_catalog").count(), 0)
        self.assertIn("DRY RUN summary", out.getvalue())

    def test_seed_device_catalog_creates_unpriced_drafts_only(self):
        call_command("seed_device_catalog", stdout=StringIO())

        self.assertEqual(DeviceDeal.objects.filter(catalog_source="seed_device_catalog").count(), 40)
        samsung = DeviceDeal.objects.get(
            brand__name="Samsung",
            model_name="Galaxy A15",
            specs="4GB RAM / 128GB storage",
            condition=DeviceDeal.CONDITION_NEW,
        )
        # Seed placeholders are never prices and never published.
        self.assertEqual(samsung.publication_status, DeviceDeal.STATUS_DRAFT)
        self.assertEqual(samsung.selling_price, Decimal("0"))
        self.assertEqual(samsung.stock_status, DeviceDeal.STOCK_OUT)
        self.assertIn("Set a cash selling price.", samsung.publication_blockers())
        from deals.catalog import merchant_offer_queryset, public_offers
        self.assertFalse(merchant_offer_queryset().filter(pk=samsung.pk).exists())
        self.assertNotIn(samsung, public_offers())
        self.assertGreater(samsung.popularity_score, 0)

    def test_refresh_never_overwrites_hq_prices_or_publication(self):
        brand = DeviceBrand.objects.create(name="Tecno")
        hq_offer = DeviceDeal.objects.create(
            brand=brand, model_name="Spark 50", specs="4GB RAM / 128GB storage", condition=DeviceDeal.CONDITION_NEW,
            cash_price=Decimal("900000"), default_cash_price=Decimal("900000"), deposit_percent=Decimal("14"),
            publication_status=DeviceDeal.STATUS_PUBLISHED, pricing_version=4,
        )
        call_command("seed_device_catalog", stdout=StringIO())
        call_command("seed_device_catalog", stdout=StringIO())
        hq_offer.refresh_from_db()
        self.assertEqual(hq_offer.cash_price, Decimal("900000"))
        self.assertEqual(hq_offer.deposit_percent, Decimal("14"))
        self.assertEqual(hq_offer.publication_status, DeviceDeal.STATUS_PUBLISHED)
        self.assertEqual(hq_offer.pricing_version, 4)

    def test_seed_device_catalog_is_idempotent(self):
        call_command("seed_device_catalog", stdout=StringIO())
        first_count = DeviceDeal.objects.filter(catalog_source="seed_device_catalog").count()

        call_command("seed_device_catalog", stdout=StringIO())

        self.assertEqual(DeviceDeal.objects.filter(catalog_source="seed_device_catalog").count(), first_count)

    def test_update_only_skips_missing_records(self):
        out = StringIO()

        call_command("seed_device_catalog", "--update-only", stdout=out)

        self.assertEqual(DeviceDeal.objects.filter(catalog_source="seed_device_catalog").count(), 0)
        self.assertIn("40 skipped", out.getvalue())

    def test_clear_deletes_only_seeded_catalog_records(self):
        brand = DeviceBrand.objects.create(name="Custom")
        DeviceDeal.objects.create(
            brand=brand,
            model_name="Owner Created",
            specs="4GB RAM / 128GB storage",
            cash_price=Decimal("100000.00"),
            min_cash_price=Decimal("95000.00"),
            max_cash_price=Decimal("110000.00"),
            default_cash_price=Decimal("100000.00"),
            deposit_percent=Decimal("13.00"),
            loan_multiplier=Decimal("2.50"),
            term_months=12,
            total_12_month_price=Decimal("250000.00"),
            catalog_source="",
        )
        call_command("seed_device_catalog", stdout=StringIO())

        call_command("seed_device_catalog", "--clear", stdout=StringIO())

        self.assertEqual(DeviceDeal.objects.filter(catalog_source="seed_device_catalog").count(), 0)
        self.assertTrue(DeviceDeal.objects.filter(model_name="Owner Created").exists())


class NormalizeBrandsCommandTests(TestCase):
    def _make_brand(self, name):
        brand, _ = DeviceBrand.objects.get_or_create(name=name, defaults={"is_active": True})
        return brand

    def _make_deal(self, brand, model="Test Model"):
        return DeviceDeal.objects.create(
            brand=brand,
            model_name=model,
            specs="4GB+128GB",
            min_cash_price=Decimal("300000"),
            max_cash_price=Decimal("400000"),
            default_cash_price=Decimal("350000"),
            cash_price=Decimal("350000"),
            deposit_percent=Decimal("13"),
            loan_multiplier=Decimal("2.5"),
            term_months=12,
            total_12_month_price=Decimal("875000"),
        )

    def test_normalize_merges_redmi_into_redmi_xiaomi(self):
        redmi = self._make_brand("Redmi")
        redmi_xiaomi = self._make_brand("Redmi/Xiaomi")
        deal = self._make_deal(redmi, model="Redmi A3")

        call_command("normalize_brands", stdout=StringIO())

        deal.refresh_from_db()
        self.assertEqual(deal.brand.name, "Redmi/Xiaomi")
        # Old Redmi brand should be deleted
        self.assertFalse(DeviceBrand.objects.filter(name="Redmi").exists())

    def test_normalize_dry_run_does_not_change_db(self):
        redmi = self._make_brand("Redmi")
        deal = self._make_deal(redmi, model="Redmi Test")

        call_command("normalize_brands", "--dry-run", stdout=StringIO())

        deal.refresh_from_db()
        # Deal should still point to "Redmi"
        self.assertEqual(deal.brand.name, "Redmi")

    def test_brand_name_list_has_no_duplicates(self):
        """After normalisation, view should not list duplicate brand names."""
        self._make_brand("Redmi")
        self._make_brand("Redmi/Xiaomi")
        self._make_brand("TECNO")
        self._make_brand("Tecno")

        call_command("normalize_brands", stdout=StringIO())

        brand_names = list(DeviceBrand.objects.values_list("name", flat=True))
        self.assertEqual(len(brand_names), len(set(brand_names)), "Duplicate brand names found")
