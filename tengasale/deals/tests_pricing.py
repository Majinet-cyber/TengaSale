"""HQ Products & Pricing, the shared quote, and merchant price controls."""
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from accounts.utils import assign_role
from applications.models import FinancingApplication
from core.models import AuditLog
from deals.models import DealPriceChange, DeviceBrand, DeviceDeal
from deals.quote import quote, quote_for_deal


def make_user(username, role):
    user = get_user_model().objects.create_user(username=username, password="test-pass-123")
    assign_role(user, role)
    return user


def make_deal(**kw):
    brand = kw.pop("brand", None) or DeviceBrand.objects.get_or_create(name="Samsung")[0]
    values = dict(
        brand=brand, model_name="Galaxy A17", specs="4+128", cash_price=Decimal("900000"),
        default_cash_price=Decimal("900000"), deposit_percent=Decimal("14"), loan_multiplier=Decimal("2.5"),
        term_months=12, is_active=True, stock_status=DeviceDeal.STOCK_IN,
        publication_status=DeviceDeal.STATUS_PUBLISHED, photo_key="samsung-galaxy-a17",
    )
    values.update(kw)
    return DeviceDeal.objects.create(**values)


def price_post(deal, **overrides):
    data = {
        "cash_price": "900000", "deposit_percent": "14", "loan_multiplier": "2.5", "term_months": "12",
        "installment_frequency": "daily", "stock_status": DeviceDeal.STOCK_IN, "condition": deal.condition,
        "model_name": deal.model_name, "specs": deal.specs, "photo_key": deal.photo_key,
        "pricing_version": str(deal.pricing_version), "action": "publish",
    }
    data.update(overrides)
    return data


class QuoteInvariantTests(TestCase):
    def test_deposit_plus_instalments_equals_total_for_every_schedule(self):
        for cash in ("770000", "900000", "123457"):
            for pct in ("13", "14", "16"):
                for term in (3, 6, 12):
                    for freq in ("daily", "weekly", "monthly"):
                        q = quote(cash_price=cash, loan_multiplier="2.5", deposit_percent=pct, term_months=term, frequency=freq)
                        self.assertTrue(q.is_valid, q.errors)
                        paid = q.deposit + q.installment * (q.installment_count - 1) + q.final_installment
                        self.assertEqual(paid, q.contract_total, (cash, pct, term, freq))
                        self.assertEqual(q.total_payable, q.contract_total)
                        self.assertGreaterEqual(q.final_installment, q.installment)

    def test_amounts_are_kept_distinct(self):
        q = quote(cash_price="900000", loan_multiplier="2.5", deposit_percent="14", term_months=12, procurement_cost="610000")
        self.assertEqual(q.cash_price, Decimal("900000"))
        self.assertEqual(q.contract_total, Decimal("2250000"))
        self.assertEqual(q.deposit, Decimal("315000"))
        self.assertEqual(q.amount_financed, Decimal("1935000"))
        self.assertNotIn("procurement_cost", q.snapshot())

    def test_invalid_inputs_are_reported_not_defaulted(self):
        q = quote(cash_price="0", loan_multiplier="2.5", deposit_percent="14", term_months=12)
        self.assertFalse(q.is_valid)
        q = quote(cash_price="900000", loan_multiplier="2.5", deposit_percent="14", term_months=9)
        self.assertFalse(q.is_valid)


class HQPricingTests(TestCase):
    def setUp(self):
        self.hq = make_user("hq", "hq")
        self.client.force_login(self.hq)
        self.deal = make_deal()

    def url(self):
        return reverse("hq_product_edit", args=[self.deal.pk])

    def test_list_and_editor_load(self):
        self.assertContains(self.client.get(reverse("hq_products")), "Galaxy A17")
        response = self.client.get(self.url())
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'name="cash_price"')

    def test_price_change_persists_versions_and_audits(self):
        response = self.client.post(self.url(), price_post(self.deal, cash_price="880000"))
        self.assertRedirects(response, f"{reverse('hq_products')}?saved={self.deal.pk}")
        self.deal.refresh_from_db()
        self.assertEqual(self.deal.selling_price, Decimal("880000"))
        self.assertEqual(self.deal.pricing_version, 2)
        change = DealPriceChange.objects.get(deal=self.deal)
        self.assertEqual(change.changed_by, self.hq)
        self.assertEqual((change.from_version, change.to_version), (1, 2))
        self.assertTrue(AuditLog.objects.filter(action="hq_offer_price_change", object_id=str(self.deal.pk)).exists())

    def test_price_history_is_immutable(self):
        self.client.post(self.url(), price_post(self.deal, cash_price="880000"))
        change = DealPriceChange.objects.get(deal=self.deal)
        change.note = "edited"
        with self.assertRaises(Exception):
            change.save()

    def test_stale_version_is_a_conflict_and_saves_nothing(self):
        self.client.post(self.url(), price_post(self.deal, cash_price="880000"))
        response = self.client.post(self.url(), price_post(self.deal, cash_price="860000", pricing_version="1"))
        self.assertEqual(response.status_code, 409)
        self.deal.refresh_from_db()
        self.assertEqual(self.deal.selling_price, Decimal("880000"))

    def test_deposit_outside_policy_is_rejected(self):
        response = self.client.post(self.url(), price_post(self.deal, deposit_percent="5"))
        self.assertEqual(response.status_code, 400)
        self.deal.refresh_from_db()
        self.assertEqual(self.deal.deposit_percent, Decimal("14"))

    def test_existing_application_keeps_its_quote_after_repricing(self):
        merchant = make_user("m1", "merchant")
        app = FinancingApplication.objects.create(created_by=merchant)
        app.apply_deal_selection(self.deal, self.deal.selling_price)
        app.save()
        before = dict(app.quote_snapshot)
        self.client.post(self.url(), price_post(self.deal, cash_price="800000"))
        app.refresh_from_db()
        self.assertEqual(app.quote_snapshot, before)
        self.assertTrue(app.quote_is_stale)

    def test_non_hq_users_cannot_open_or_post(self):
        for role in ("merchant", "underwriter"):
            self.client.force_login(make_user(f"u-{role}", role))
            self.assertNotEqual(self.client.get(self.url()).status_code, 200)
            self.client.post(self.url(), price_post(self.deal, cash_price="1"))
            self.deal.refresh_from_db()
            self.assertEqual(self.deal.selling_price, Decimal("900000"))


class HQDraftOnLiveOfferTests(TestCase):
    """Saving a draft of a published offer leaves the live terms intact (brief §6)."""

    def setUp(self):
        self.hq = make_user("hq-d", "hq")
        self.client.force_login(self.hq)
        self.deal = make_deal()
        self.url = reverse("hq_product_edit", args=[self.deal.pk])

    def test_draft_keeps_live_price_version_and_quotes(self):
        self.deal.refresh_from_db()
        live = quote_for_deal(self.deal).snapshot()
        response = self.client.post(self.url, price_post(self.deal, cash_price="850000", action="draft"))
        self.assertEqual(response.status_code, 302)
        self.deal.refresh_from_db()
        self.assertEqual(self.deal.selling_price, Decimal("900000"))
        self.assertEqual(self.deal.pricing_version, 1)
        self.assertEqual(quote_for_deal(self.deal).snapshot(), live)
        self.assertEqual(self.deal.pending_changes["cash_price"], "850000")
        self.assertFalse(DealPriceChange.objects.filter(deal=self.deal).exists())
        self.assertTrue(AuditLog.objects.filter(action="hq_offer_draft_saved", object_id=str(self.deal.pk)).exists())
        # Reopening the editor shows the draft values and the unchanged live offer.
        page = self.client.get(self.url)
        self.assertContains(page, 'data-testid="pending-draft"')
        self.assertContains(page, 'value="850000"')

    def test_publish_applies_the_draft_and_clears_it(self):
        self.client.post(self.url, price_post(self.deal, cash_price="850000", action="draft"))
        self.client.post(self.url, price_post(self.deal, cash_price="850000", action="publish"))
        self.deal.refresh_from_db()
        self.assertEqual(self.deal.selling_price, Decimal("850000"))
        self.assertEqual(self.deal.pricing_version, 2)
        self.assertEqual(self.deal.pending_changes, {})

    def test_discard_removes_the_draft_only(self):
        self.client.post(self.url, price_post(self.deal, cash_price="850000", action="draft"))
        self.client.post(self.url, price_post(self.deal, action="discard"))
        self.deal.refresh_from_db()
        self.assertEqual(self.deal.pending_changes, {})
        self.assertEqual(self.deal.selling_price, Decimal("900000"))

    def test_draft_on_a_stale_version_is_a_conflict(self):
        self.client.post(self.url, price_post(self.deal, cash_price="880000", action="publish"))
        response = self.client.post(self.url, price_post(self.deal, cash_price="870000", action="draft", pricing_version="1"))
        self.assertEqual(response.status_code, 409)
        self.deal.refresh_from_db()
        self.assertEqual(self.deal.pending_changes, {})

    def test_save_returns_to_the_filtered_list_and_marks_the_row(self):
        response = self.client.post(self.url, price_post(self.deal, cash_price="850000", action="draft",
                                                         return_query="brand=Samsung&status=published&next=https://evil.example"))
        self.assertEqual(response["Location"], f"{reverse('hq_products')}?brand=Samsung&status=published&saved={self.deal.pk}")
        page = self.client.get(response["Location"])
        self.assertContains(page, "is-just-saved")
        self.assertContains(page, 'data-testid="pending-draft-pill"')

    def test_unpublished_offer_saves_directly(self):
        draft = make_deal(model_name="Galaxy A07", publication_status=DeviceDeal.STATUS_DRAFT)
        url = reverse("hq_product_edit", args=[draft.pk])
        self.client.post(url, price_post(draft, cash_price="400000", action="save"))
        draft.refresh_from_db()
        self.assertEqual(draft.selling_price, Decimal("400000"))
        self.assertEqual(draft.publication_status, DeviceDeal.STATUS_DRAFT)


class MerchantPriceControlTests(TestCase):
    def setUp(self):
        self.merchant = make_user("merchant-a", "merchant")
        self.client.force_login(self.merchant)
        self.deal = make_deal()
        self.app = FinancingApplication.objects.create(
            created_by=self.merchant, customer_name="Jane Banda", national_id="RQXFVZC9",
            customer_phone="990870616", status="customer_details",
        )

    def test_tampered_price_is_rejected(self):
        response = self.client.post(reverse("choose_device", args=[self.app.id]), {"deal_id": self.deal.id, "selected_cash_price": "100"})
        self.assertEqual(response.status_code, 200)
        self.app.refresh_from_db()
        self.assertIsNone(self.app.deal)

    def test_draft_offer_cannot_be_selected(self):
        draft = make_deal(model_name="Draft phone", publication_status=DeviceDeal.STATUS_DRAFT)
        self.client.post(reverse("choose_device", args=[self.app.id]), {"deal_id": draft.id, "selected_cash_price": "900000"})
        self.app.refresh_from_db()
        self.assertIsNone(self.app.deal)

    def test_valid_selection_stores_server_quote(self):
        response = self.client.post(reverse("choose_device", args=[self.app.id]), {"deal_id": self.deal.id, "selected_cash_price": "900000"})
        self.assertEqual(response.status_code, 302)
        self.app.refresh_from_db()
        self.deal.refresh_from_db()
        self.assertEqual(self.app.quote_snapshot, quote_for_deal(self.deal).snapshot())
        self.assertEqual(self.app.quote_snapshot["installment"], self.app.quote_snapshot["final_installment"])
        self.assertEqual(self.app.quote_pricing_version, self.deal.pricing_version)

    def test_quote_endpoint_is_owner_only(self):
        other = make_user("merchant-b", "merchant")
        url = reverse("choose_device_quote", args=[self.app.id]) + f"?deal={self.deal.id}"
        self.assertEqual(self.client.get(url).status_code, 200)
        self.client.force_login(other)
        self.assertEqual(self.client.get(url).status_code, 404)

    def test_quote_endpoint_refuses_other_prices(self):
        url = reverse("choose_device_quote", args=[self.app.id]) + f"?deal={self.deal.id}&price=1"
        self.assertEqual(self.client.get(url).status_code, 400)


class HQCommunicationsViewTests(TestCase):
    def test_page_loads_for_hq_with_masked_numbers_only(self):
        from communications.models import SMSLog

        SMSLog.objects.create(phone_number="+265990870616", message="secret 123456", purpose=SMSLog.PURPOSE_OTP, status=SMSLog.STATUS_FAILED)
        self.client.force_login(make_user("hq2", "hq"))
        response = self.client.get(reverse("hq_communications") + "?tab=sms&status=")
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "990870616")
        self.assertNotContains(response, "123456")
        self.assertContains(response, "26599***616")
        for tab in ("ussd", "payments"):
            self.assertEqual(self.client.get(reverse("hq_communications") + f"?tab={tab}").status_code, 200)

    def test_merchant_cannot_open(self):
        self.client.force_login(make_user("m3", "merchant"))
        self.assertNotEqual(self.client.get(reverse("hq_communications")).status_code, 200)


class BriefArithmeticAndPolicyTests(TestCase):
    """Master brief §6: arithmetic fixture (never seeded as policy), one deposit
    policy for the model and the HQ service, and a deliberate zero deposit."""

    def test_arithmetic_fixture_totals_exactly(self):
        from deals.quote import quote

        # K150,000 upfront + 360 payments of K3,000 = K1,230,000
        q = quote(cash_price=Decimal("492000"), loan_multiplier=Decimal("2.5"),
                  deposit_percent=Decimal("150000") / Decimal("1230000") * 100, term_months=12, frequency="daily")
        self.assertEqual(q.deposit, Decimal("150000.00"))
        self.assertEqual((q.installment_count, q.installment, q.final_installment), (360, Decimal("3000.00"), Decimal("3000.00")))
        self.assertEqual(q.total_payable, Decimal("1230000.00"))
        self.assertEqual(q.deposit + q.installment * (q.installment_count - 1) + q.final_installment, q.total_payable)

    def test_zero_deposit_is_kept_as_zero_and_balances(self):
        from deals.quote import quote

        q = quote(cash_price=Decimal("492000"), loan_multiplier=Decimal("2.5"), deposit_percent=Decimal("0"),
                  term_months=12, frequency="daily")
        self.assertEqual(q.deposit, Decimal("0.00"))
        self.assertEqual(q.errors, ())
        self.assertEqual(q.installment * (q.installment_count - 1) + q.final_installment, q.total_payable)

    def test_model_and_hq_service_share_one_deposit_policy(self):
        from django.core.exceptions import ValidationError
        from django.test import override_settings

        from deals.models import DeviceBrand, DeviceDeal, validate_deposit_policy
        from deals.pricing import deposit_bounds

        with self.assertRaises(ValidationError):
            validate_deposit_policy(Decimal("12"))
        with override_settings(TENGA_DEPOSIT_PERCENT_MIN="0", TENGA_DEPOSIT_PERCENT_MAX="16"):
            self.assertEqual(deposit_bounds(), (Decimal("0"), Decimal("16")))
            validate_deposit_policy(Decimal("0"))
            deal = DeviceDeal(brand=DeviceBrand.objects.create(name="Itel"), model_name="City 200", specs="4+64",
                              cash_price=Decimal("200000"), default_cash_price=Decimal("200000"),
                              deposit_percent=Decimal("0"))
            deal.full_clean(exclude=["slug"]) if hasattr(deal, "slug") else deal.full_clean()
