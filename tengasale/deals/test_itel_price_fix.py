from decimal import Decimal
from importlib import import_module

from django.apps import apps
from django.test import TestCase

from deals.models import DeviceBrand, DeviceDeal

fix_price = import_module("deals.migrations.0011_fix_itel_p80_price").fix_price


class ItelP80PriceFixTests(TestCase):
    def make(self, model="P80", cash="770000", default="77000"):
        brand, _ = DeviceBrand.objects.get_or_create(name="Itel")
        return DeviceDeal.objects.create(brand=brand, model_name=model, specs="4+128",
                                         cash_price=Decimal(cash), default_cash_price=Decimal(default))

    def test_typo_is_corrected_to_770k_and_conflict_clears(self):
        deal = self.make()
        version = deal.pricing_version
        fix_price(apps, None)
        deal.refresh_from_db()
        self.assertEqual(deal.default_cash_price, Decimal("770000"))
        self.assertFalse(deal.has_conflicting_prices)
        self.assertEqual(deal.pricing_version, version + 1)

    def test_other_values_and_models_are_untouched(self):
        other_price = self.make(cash="780000", default="77000")
        other_model = self.make(model="A100C")
        fix_price(apps, None)
        other_price.refresh_from_db()
        other_model.refresh_from_db()
        self.assertEqual(other_price.default_cash_price, Decimal("77000"))
        self.assertEqual(other_model.default_cash_price, Decimal("77000"))
