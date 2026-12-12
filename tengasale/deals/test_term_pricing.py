"""Release-blocking regression: the price a customer agrees to depends on the plan
length chosen at sale. A shorter plan must never be offered at the 12-month total.

Isolated test offer from the brief: cash MWK 900,000, multiplier 2.5, deposit 13%,
3 months 25% off and 6 months 15% off the 12-month total. These percentages are test
values only; real offers carry HQ-approved terms.
"""
from decimal import Decimal

from django.test import TestCase
from django.urls import reverse

from applications.models import FinancingApplication
from deals.models import DeviceDeal
from deals.quote import plan_options, quote, quote_for_deal, term_plan_problems

from .tests_pricing import make_deal, make_user, price_post

BRIEF_TERMS = {"3": "25", "6": "15", "12": "0"}

# term: (total, saving vs 12 months, deposit, regular count, regular, final)
BRIEF_TABLE = {
    3: ("1687500", "562500", "219375", 89, "16312", "16357"),
    6: ("1912500", "337500", "248625", 179, "9243", "9378"),
    12: ("2250000", "0", "292500", 359, "5437", "5617"),
}


def brief_deal(**kw):
    return make_deal(deposit_percent=Decimal("13"), term_discounts=dict(BRIEF_TERMS), **kw)


class TermPriceCalculationTests(TestCase):
    def test_brief_table_exactly(self):
        deal = brief_deal()
        for term, (total, saving, deposit, count, regular, final) in BRIEF_TABLE.items():
            q = quote_for_deal(deal, term_months=term)
            self.assertTrue(q.is_valid, q.errors)
            self.assertEqual(q.total_payable, Decimal(total), term)
            self.assertEqual(q.term_saving, Decimal(saving), term)
            self.assertEqual(q.deposit, Decimal(deposit), term)
            self.assertEqual(q.installment_count - 1, count, term)
            self.assertEqual(q.installment, Decimal(regular), term)
            self.assertEqual(q.final_installment, Decimal(final), term)
            self.assertEqual(q.deposit + q.installment * (q.installment_count - 1) + q.final_installment, q.total_payable)

    def test_shorter_plans_cost_less_on_the_same_offer(self):
        totals = [q.total_payable for q in plan_options(brief_deal())]
        self.assertEqual(totals, sorted(totals))
        self.assertEqual(len(set(totals)), 3)

    def test_weekly_monthly_and_zero_deposit_schedules_reconcile(self):
        for freq in ("weekly", "monthly"):
            for pct in ("0", "13"):
                for term, discount in ((3, "25"), (6, "15"), (12, "0")):
                    q = quote(cash_price="900000", loan_multiplier="2.5", deposit_percent=pct, term_months=term,
                              frequency=freq, term_discount_percent=discount)
                    self.assertTrue(q.is_valid, q.errors)
                    self.assertEqual(q.deposit + q.installment * (q.installment_count - 1) + q.final_installment, q.contract_total)
                    if pct == "0":
                        self.assertEqual(q.deposit, Decimal("0.00"))

    def test_rounding_keeps_whole_kwacha_instalments(self):
        q = quote(cash_price="123457", loan_multiplier="2.37", deposit_percent="13", term_months=3, term_discount_percent="25")
        self.assertEqual(q.installment, q.installment.quantize(Decimal("1")))
        self.assertEqual(q.deposit + q.installment * (q.installment_count - 1) + q.final_installment, q.contract_total)

    def test_invalid_plan_sets_are_reported(self):
        self.assertIn("lower than", " ".join(term_plan_problems(900000, "2.5", {"3": "0", "6": "0", "12": "0"})))
        self.assertIn("lower than", " ".join(term_plan_problems(900000, "2.5", {"3": "10", "6": "15", "12": "0"})))
        self.assertIn("reference price", " ".join(term_plan_problems(900000, "2.5", {"12": "5"})))
        self.assertIn("3, 6 or 12", " ".join(term_plan_problems(900000, "2.5", {"9": "5"})))
        self.assertEqual(term_plan_problems(900000, "2.5", BRIEF_TERMS), [])

    def test_unpublished_plan_length_is_refused(self):
        legacy = make_deal(model_name="Legacy")  # no plan prices: only its 12-month plan
        self.assertEqual(legacy.offered_terms(), [12])
        q = quote_for_deal(legacy, term_months=3)
        self.assertFalse(q.is_valid)
        self.assertIn("not offered", " ".join(q.errors))

    def test_legacy_and_invalid_configurations_are_flagged_for_hq(self):
        self.assertTrue(any("Only the 12-month plan" in w for w in make_deal(model_name="L1").pricing_warnings()))
        bad = make_deal(model_name="Bad", term_discounts={"3": "0", "12": "0"})
        self.assertTrue(any("lower than" in b for b in bad.publication_blockers()))


class MerchantPlanSelectionTests(TestCase):
    def setUp(self):
        self.merchant = make_user("plan-merchant", "merchant")
        self.client.force_login(self.merchant)
        self.deal = brief_deal()
        self.app = FinancingApplication.objects.create(
            created_by=self.merchant, customer_name="Synthetic Customer", national_id="SYNTH001",
            customer_phone="990000001", status="customer_details",
        )

    def choose(self, **extra):
        data = {"deal_id": self.deal.id, "selected_cash_price": "900000", "pricing_version": self.deal.pricing_version}
        data.update(extra)
        return self.client.post(reverse("choose_device", args=[self.app.id]), data)

    def test_quote_endpoint_differs_by_term_and_lists_plans(self):
        url = reverse("choose_device_quote", args=[self.app.id]) + f"?deal={self.deal.id}"
        three = self.client.get(url + "&term=3").json()
        twelve = self.client.get(url + "&term=12").json()
        self.assertEqual(three["quote"]["total_payable"], "1687500.00")
        self.assertEqual(twelve["quote"]["total_payable"], "2250000.00")
        self.assertEqual(three["quote"]["term_saving"], "562500.00")
        self.assertNotIn("early_payoff", three)
        self.assertEqual([p["term"] for p in three["plans"]], [3, 6, 12])
        self.assertEqual(three["plans"][1]["saving"], "337500.00")

    def test_three_month_choice_persists_its_own_total_and_schedule(self):
        response = self.choose(term_months="3", calculated_total_loan="1", calculated_deposit_amount="1")
        self.assertEqual(response.status_code, 302)
        self.app.refresh_from_db()
        self.assertEqual(self.app.term_months, 3)
        self.assertEqual(self.app.calculated_total_loan, Decimal("1687500"))
        self.assertEqual(self.app.calculated_deposit_amount, Decimal("219375"))
        snap = self.app.quote_snapshot
        self.assertEqual((snap["total_payable"], snap["installment"], snap["final_installment"]), ("1687500.00", "16312.00", "16357.00"))
        self.assertEqual(snap["term_discount_percent"], "25")

    def test_unoffered_term_and_stale_pricing_are_rejected(self):
        legacy = make_deal(model_name="Legacy only 12")
        self.client.post(reverse("choose_device", args=[self.app.id]),
                         {"deal_id": legacy.id, "selected_cash_price": "900000", "term_months": "3", "pricing_version": legacy.pricing_version})
        self.app.refresh_from_db()
        self.assertIsNone(self.app.deal)
        response = self.choose(term_months="6", pricing_version=self.deal.pricing_version - 1)
        self.assertContains(response, "HQ updated this phone")
        self.app.refresh_from_db()
        self.assertIsNone(self.app.deal)

    def test_agreed_quote_survives_later_repricing(self):
        self.choose(term_months="6")
        self.app.refresh_from_db()
        agreed = dict(self.app.quote_snapshot)
        DeviceDeal.objects.filter(pk=self.deal.pk).update(term_discounts={"3": "30", "6": "20", "12": "0"}, pricing_version=self.deal.pricing_version + 1)
        self.app.refresh_from_db()
        self.assertEqual(self.app.quote_snapshot, agreed)
        self.assertEqual(self.app.calculated_total_loan, Decimal("1912500"))
        self.assertTrue(self.app.quote_is_stale)


class HQPlanEditorTests(TestCase):
    def setUp(self):
        self.client.force_login(make_user("plan-hq", "hq"))
        self.deal = make_deal()

    def post(self, **plans):
        data = price_post(self.deal, plans_form="1", deposit_percent="13", **plans)
        data.pop("term_months")
        return self.client.post(reverse("hq_product_edit", args=[self.deal.pk]), data)

    def test_saving_valid_plans_publishes_every_term(self):
        response = self.post(term_enabled_3="on", term_discount_3="25", term_enabled_6="on", term_discount_6="15", term_enabled_12="on")
        self.assertEqual(response.status_code, 302)
        self.deal.refresh_from_db()
        self.assertEqual(self.deal.term_discounts, BRIEF_TERMS)
        self.assertEqual(self.deal.offered_terms(), [3, 6, 12])
        self.assertEqual(self.deal.term_months, 12)

    def test_plans_that_do_not_get_cheaper_are_refused_and_input_kept(self):
        response = self.post(term_enabled_3="on", term_discount_3="10", term_enabled_6="on", term_discount_6="15", term_enabled_12="on")
        self.assertEqual(response.status_code, 400)
        self.assertContains(response, "must be lower than", status_code=400)
        self.assertContains(response, 'value="10"', status_code=400)
        self.deal.refresh_from_db()
        self.assertEqual(self.deal.term_discounts, {})

    def test_preview_shows_every_plan_before_publication(self):
        data = price_post(self.deal, plans_form="1", deposit_percent="13", term_enabled_3="on", term_discount_3="25",
                          term_enabled_6="on", term_discount_6="15", term_enabled_12="on")
        response = self.client.post(reverse("hq_product_quote", args=[self.deal.pk]), data)
        self.assertContains(response, 'data-testid="plan-row-3"')
        self.assertContains(response, "1,687,500")
        self.assertContains(response, "219,375")


class ZeroDepositPlanTests(TestCase):
    def test_zero_deposit_plan_is_preserved_into_contract_pricing(self):
        from core.commercial import pricing_from_application, validate_application_pricing

        merchant = make_user("zero-merchant", "merchant")
        deal = make_deal(deposit_percent=Decimal("0"), term_discounts=dict(BRIEF_TERMS))
        app = FinancingApplication.objects.create(created_by=merchant, customer_name="Synthetic Zero", national_id="SYNTH002",
                                                  customer_phone="990000002", status="customer_details")
        app.apply_deal_selection(deal, Decimal("900000"), term_months=6)
        app.save()
        pricing = pricing_from_application(app)
        self.assertEqual(pricing["deposit_required"], Decimal("0.00"))
        self.assertEqual(pricing["contract_total"], Decimal("1912500.00"))
        ok, missing = validate_application_pricing(app)
        self.assertNotIn("deposit required", missing)


class DevicePhotoFrameTests(TestCase):
    """Reported defect: a tall phone photo (1024x3212) outgrew its 4:3 frame and was
    cropped, because height:100% could not resolve against an aspect-ratio box. The
    image is now pinned to the frame box (browser-verified; this guards the rule)."""

    def test_photo_is_pinned_inside_its_frame_and_contained(self):
        from pathlib import Path
        import re

        from django.conf import settings

        css = (Path(settings.BASE_DIR) / "static/css/tenga-design-system.css").read_text(encoding="utf-8")
        rule = re.search(r"\.tg-device-photo img \{([^}]*)\}", css).group(1)
        for needed in ("position: absolute", "inset: 0", "object-fit: contain", "height: 100% !important"):
            self.assertIn(needed, rule)
        frame = re.search(r"\.tg-device-photo \{([^}]*)\}", css).group(1)
        self.assertIn("position: relative", frame)
        self.assertIn("overflow: hidden", frame)
