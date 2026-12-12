"""A phone chosen on the public site keeps its offer ID and price version, and the
server revalidates it against the live catalogue before anyone relies on it."""
from decimal import Decimal
from unittest.mock import patch

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse

from deals.models import DeviceDeal
from deals.quote import quote_for_deal

from .test_catalogue_fallback import published_deal
from .views import _get_public_phone_offers, _hero_offer, selected_offer_summary


class PublicOfferHandoffTests(TestCase):
    def setUp(self):
        cache.clear()
        self.deal = published_deal()
        self.quote = quote_for_deal(self.deal)

    def payload(self, **extra):
        data = {
            "full_name": "Thoko Mbewe", "email": "thoko@example.com", "phone": "+265991234567",
            "category": "new_application", "subject": "Phone enquiry: TECNO Spark 50",
            "message": "I would like this phone. Which merchant is closest to me?",
            "consent": "on", "website": "", "originating_page": "https://example.test/#support",
        }
        data.update(extra)
        return data

    def test_offer_card_carries_the_full_schedule(self):
        offer = _get_public_phone_offers()[0]
        self.assertEqual(offer["installment_count"], self.quote.installment_count)
        self.assertEqual(offer["total"], int(self.quote.total_payable))
        self.assertEqual(offer["version"], self.deal.pricing_version)
        final = offer["final_installment"] if offer["final_installment"] is not None else offer["installment"]
        self.assertEqual(
            offer["deposit"] + offer["installment"] * (offer["installment_count"] - 1) + final,
            offer["total"],
        )

    def test_deep_link_prefills_the_enquiry_with_the_revalidated_offer(self):
        response = self.client.get(f"/?offer={self.deal.pk}&v={self.deal.pricing_version}")
        self.assertContains(response, 'data-testid="selected-offer"')
        self.assertContains(response, f'value="{self.deal.pk}"')
        self.assertContains(response, "Phone enquiry:")
        self.assertEqual(response.context["selected_offer"]["id"], self.deal.pk)
        self.assertFalse(response.context["selected_offer"]["changed"])

    def test_unknown_or_unpublished_offer_is_ignored(self):
        self.assertIsNone(selected_offer_summary("abc"))
        self.assertIsNone(selected_offer_summary(999999))
        self.deal.publication_status = DeviceDeal.STATUS_DRAFT
        self.deal.save(update_fields=["publication_status"])
        response = self.client.get(f"/?offer={self.deal.pk}")
        self.assertIsNone(response.context["selected_offer"])

    @override_settings(TENGA_SUPPORT_EMAIL="support@tenga.africa", TENGA_SUPPORT_EMAIL_DELIVERY_ENABLED=True)
    @patch("website.views.EmailMessage")
    def test_enquiry_email_states_current_terms_and_flags_a_price_change(self, email_message):
        email_message.return_value.send.return_value = 1
        old_version = self.deal.pricing_version
        DeviceDeal.objects.filter(pk=self.deal.pk).update(pricing_version=old_version + 1)
        response = self.client.post(reverse("website_contact"), self.payload(offer=self.deal.pk, offer_version=old_version))
        self.assertEqual(response.status_code, 302)
        body = email_message.call_args.kwargs["body"]
        self.assertIn(f"offer #{self.deal.pk}, price version {old_version + 1}", body)
        self.assertIn(f"total MWK {int(self.quote.total_payable):,}", body)
        self.assertIn("the price changed after the customer viewed it", body)

    @override_settings(TENGA_SUPPORT_EMAIL="support@tenga.africa", TENGA_SUPPORT_EMAIL_DELIVERY_ENABLED=True)
    @patch("website.views.EmailMessage")
    def test_enquiry_for_a_withdrawn_offer_says_so(self, email_message):
        email_message.return_value.send.return_value = 1
        pk = self.deal.pk
        self.deal.publication_status = DeviceDeal.STATUS_DRAFT
        self.deal.save(update_fields=["publication_status"])
        self.client.post(reverse("website_contact"), self.payload(offer=pk, offer_version=1))
        self.assertIn(f"offer #{pk} (no longer on sale)", email_message.call_args.kwargs["body"])

    def test_hero_uses_a_real_catalogue_photo(self):
        hero = _hero_offer(_get_public_phone_offers())
        self.assertEqual(hero["id"], self.deal.pk)
        self.assertTrue(hero["image"].endswith(".webp"))
        response = self.client.get("/")
        self.assertContains(response, 'data-testid="hero-product"')
        self.assertContains(response, hero["image"])

    def test_every_published_variant_is_listed_not_one_per_brand(self):
        brand = self.deal.brand
        published_deal(brand=brand, model_name="Spark 50", specs="8+256", cash_price=Decimal("560000"),
                       default_cash_price=Decimal("560000"))
        published_deal(brand=brand, model_name="Pop 20", specs="3+64", cash_price=Decimal("250000"),
                       default_cash_price=Decimal("250000"), photo_key="")
        self.assertEqual(len(_get_public_phone_offers()), 3)
