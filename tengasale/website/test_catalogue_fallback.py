"""Public phone catalogue on the landing page.

The landing page shows only published offers from the shared catalogue,
priced by the shared quote service. There is no invented fallback: an
empty catalogue shows an honest empty state.
"""
from decimal import Decimal

from django.test import TestCase
from django.urls import reverse

from deals.models import DeviceBrand, DeviceDeal
from deals.quote import quote_for_deal

from .views import _get_public_phone_offers


def published_deal(**kw):
    brand = kw.pop("brand", None) or DeviceBrand.objects.create(name="Tecno")
    values = dict(
        brand=brand, model_name="Spark 50", specs="4+128", default_cash_price=Decimal("480000"),
        cash_price=Decimal("480000"), deposit_percent=Decimal("13"), loan_multiplier=Decimal("2.5"),
        term_months=12, is_active=True, stock_status=DeviceDeal.STOCK_IN,
        publication_status=DeviceDeal.STATUS_PUBLISHED, photo_key="tecno-spark-50",
    )
    values.update(kw)
    return DeviceDeal.objects.create(**values)


class PublicCatalogueTests(TestCase):
    def test_empty_catalogue_shows_honest_empty_state_not_invented_plans(self):
        DeviceDeal.objects.all().delete()
        self.assertEqual(_get_public_phone_offers(), [])
        response = self.client.get(reverse("public_home"))
        self.assertContains(response, 'data-testid="catalogue-empty"')
        self.assertNotContains(response, "Illustrative plan")
        self.assertNotContains(response, "itel A50C")

    def test_published_offer_uses_the_shared_quote(self):
        deal = published_deal()
        offers = _get_public_phone_offers()
        self.assertEqual(len(offers), 1)
        offer = offers[0]
        quote = quote_for_deal(deal)
        self.assertEqual(offer["id"], deal.pk)
        self.assertFalse(offer["is_demo"])
        self.assertEqual(offer["deposit"], int(quote.deposit))
        self.assertEqual(offer["payments"], {quote.frequency: int(quote.installment)})
        self.assertIn("12 months", offer["plan"])
        self.assertTrue(offer["image"].endswith(".webp"))
        self.assertIn("SPARK 50", offer["image_alt"].upper())
        self.assertTrue(offer["logo"])
        response = self.client.get(reverse("public_home"))
        self.assertNotContains(response, 'id="catalogueEmpty"')
        content = response.content.decode()
        self.assertNotIn('"loan_multiplier"', content)
        self.assertNotIn('"procurement_cost"', content)
        offers_json = content[content.index('id="publicPhoneOffers"'):]
        offers_json = offers_json[:offers_json.index("</script>")]
        self.assertNotIn("phone-realistic.png", offers_json)

    def test_drafts_inactive_and_out_of_stock_are_hidden(self):
        brand = DeviceBrand.objects.create(name="Tecno")
        published_deal(brand=brand, model_name="Draft", publication_status=DeviceDeal.STATUS_DRAFT)
        published_deal(brand=brand, model_name="Inactive", is_active=False)
        published_deal(brand=brand, model_name="Gone", stock_status=DeviceDeal.STOCK_OUT)
        self.assertEqual(_get_public_phone_offers(), [])

    def test_unpriced_offer_is_not_shown(self):
        published_deal(default_cash_price=Decimal("0"), cash_price=Decimal("0"))
        self.assertEqual(_get_public_phone_offers(), [])

    def test_offer_without_photo_says_so_instead_of_a_generic_phone(self):
        published_deal(photo_key="", model_name="Pop 10")
        offer = _get_public_phone_offers()[0]
        self.assertEqual(offer["image"], "")
        self.assertEqual(offer["image_note"], "Photo not yet available.")
