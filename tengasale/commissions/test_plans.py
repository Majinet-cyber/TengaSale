"""Commission plans and ledger: calculation, one payment per event, history, corrections, access."""
import time
from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts import mfa
from accounts.utils import assign_role
from applications.models import FinancingApplication
from commissions import engine
from commissions.models import Commission, CommissionEntry, CommissionLedger, CommissionPlan, CommissionRule
from commissions.services import create_commission_for_payment, process_application_approval
from core.models import AuditLog
from portal.models import PaymentContract, PaymentTransaction, generate_contract_number, generate_payg_number

User = get_user_model()
_ref = iter(range(1, 10**6))


class PlanTestCase(TestCase):
    def setUp(self):
        cache.clear()
        self.admin = User.objects.create_superuser("plan-admin", "a@example.invalid", "test-pass-123")
        self.merchant = self.person("plan-merchant", "merchant")
        self.other = self.person("plan-other", "merchant")
        self.underwriter = self.person("plan-uw", "underwriter")

    def person(self, name, role):
        user = User.objects.create_user(name, password="test-pass-123")
        assign_role(user, role)
        return user

    def plan(self, btype="merchant", code="std", publish=True, rules=({"fixed_amount": Decimal("5000")},), **kw):
        plan = CommissionPlan.objects.create(code=code, name="Standard", beneficiary_type=btype, created_by=self.admin, **kw)
        for i, rule in enumerate(rules):
            CommissionRule.objects.create(plan=plan, order=i, **rule)
        return engine.publish(plan, self.admin) if publish else plan

    def contract(self, approved=None, **kw):
        app = FinancingApplication.objects.create(
            created_by=self.merchant, claimed_by=self.underwriter, reviewed_by=self.underwriter,
            reviewed_at=approved or timezone.now(), status="approved", customer_name="Synthetic Customer")
        data = dict(contract_number=generate_contract_number(), payg_number=generate_payg_number(), source_application=app,
                    customer_name="Synthetic Customer", customer_phone="880000000", device_model="Galaxy A15",
                    cash_price=Decimal("200000"), total_amount=Decimal("400000"), deposit_required=Decimal("40000"),
                    daily_price=Decimal("2000"), term_months=6, status=PaymentContract.STATUS_PENDING_ACTIVATION)
        data.update(kw)
        return PaymentContract.objects.create(**data)

    def pay(self, contract, amount, kind=PaymentTransaction.TYPE_REPAYMENT, status="paid"):
        with self.captureOnCommitCallbacks(execute=True):
            return PaymentTransaction.objects.create(
                payment_contract=contract, payment_type=kind, amount=Decimal(amount), status=status,
                commissionable_amount=Decimal(amount) if kind == PaymentTransaction.TYPE_REPAYMENT else 0,
                internal_reference=f"SYN-{next(_ref)}", paid_at=timezone.now() if status == "paid" else None)

    def activate(self, contract):
        self.pay(contract, "40000", PaymentTransaction.TYPE_DEPOSIT)
        self.save_active(contract)

    def save_active(self, contract):
        contract.status = PaymentContract.STATUS_ACTIVE
        with self.captureOnCommitCallbacks(execute=True):
            contract.save()


class CalculationTests(PlanTestCase):
    def test_percentage_uses_the_chosen_basis_exactly(self):
        facts = engine.Facts(Decimal("200000"), Decimal("40000"), Decimal("400000"), Decimal("100000"), "Galaxy A15")
        for basis, expected in (("selling_price", "5000.00"), ("principal", "4000.00"), ("contract_value", "10000.00"),
                                ("confirmed_collections", "2500.00")):
            rule = CommissionRule(method="percent", percent=Decimal("2.5"), basis=basis)
            self.assertEqual(engine.calculate(rule, facts)[1], Decimal(expected), basis)

    def test_product_and_deposit_bands_limit_a_rule(self):
        facts = engine.Facts(Decimal("200000"), Decimal("40000"), Decimal("400000"), Decimal("0"), "Galaxy A15")
        self.assertTrue(engine.rule_applies(CommissionRule(product_contains="a15"), facts))
        self.assertFalse(engine.rule_applies(CommissionRule(product_contains="A05"), facts))
        self.assertFalse(engine.rule_applies(CommissionRule(deposit_min_percent=Decimal("25")), facts))

    def test_incomplete_rules_cannot_be_published(self):
        with self.assertRaises(ValueError):
            self.plan(rules=())
        with self.assertRaises(ValidationError):
            self.plan(code="nobasis", rules=({"method": "percent", "percent": Decimal("5")},))
        with self.assertRaises(ValueError):
            self.plan(code="past", effective_from=timezone.localdate() - timedelta(days=1))


class RecordingTests(PlanTestCase):
    def test_active_status_without_a_confirmed_deposit_earns_nothing(self):
        self.plan()
        self.save_active(self.contract())
        self.assertFalse(CommissionEntry.objects.exists())

    def test_activation_earns_once_however_often_it_is_reported(self):
        self.plan()
        c = self.contract()
        self.activate(c)
        self.save_active(c)
        engine.record_event(c, CommissionRule.EVENT_ACTIVATION)
        entry = CommissionEntry.objects.get()
        self.assertEqual((entry.beneficiary, entry.amount, entry.status), (self.merchant, Decimal("5000.00"), "payable"))

    def test_a_draft_pays_nobody(self):
        self.plan(publish=False)
        self.activate(self.contract())
        self.assertFalse(CommissionEntry.objects.exists())

    def test_a_contract_approved_before_the_plan_is_not_paid_by_it(self):
        self.plan()
        self.activate(self.contract(approved=timezone.now() - timedelta(days=3)))
        self.assertFalse(CommissionEntry.objects.exists())

    def test_waiting_days_and_payment_requirement(self):
        self.plan(rules=({"fixed_amount": Decimal("5000"), "vesting_days": 7, "payable_min_paid_percent": Decimal("20")},))
        c = self.contract()
        self.activate(c)
        entry = CommissionEntry.objects.get()
        self.assertEqual(entry.status, "pending")
        engine.refresh_statuses(today=timezone.localdate() + timedelta(days=7))
        entry.refresh_from_db()
        self.assertEqual(entry.status, "earned")  # only 10% paid
        self.pay(c, "40000")
        entry.refresh_from_db()
        self.assertEqual(entry.status, "payable")

    def test_milestone_pays_once_when_reached(self):
        self.plan(rules=({"event": "collection_milestone", "milestone_percent": Decimal("25"), "fixed_amount": Decimal("3000")},))
        c = self.contract()
        self.activate(c)
        self.assertFalse(CommissionEntry.objects.exists())
        self.pay(c, "60000")
        self.pay(c, "2000")
        self.assertEqual(CommissionEntry.objects.count(), 1)

    def test_a_reversed_deposit_holds_unpaid_commission(self):
        self.plan()
        c = self.contract()
        self.activate(c)
        tx = PaymentTransaction.objects.get()
        tx.status = "reversed"
        with self.captureOnCommitCallbacks(execute=True):
            tx.save()
        self.assertEqual(CommissionEntry.objects.get().status, "on_hold")


class NoDoublePayTests(PlanTestCase):
    def test_the_older_scheme_stops_where_a_plan_applies(self):
        self.plan()
        self.plan("underwriter", "uw")
        c = self.contract()
        c.source_application.calculated_total_loan = Decimal("400000")
        c.source_application.save()
        process_application_approval(c.source_application, approved_by=self.underwriter)
        self.activate(c)
        self.assertIsNone(create_commission_for_payment(self.pay(c, "2000")))
        self.assertFalse(Commission.objects.exists())
        self.assertFalse(CommissionLedger.objects.exists())
        self.assertEqual(CommissionEntry.objects.count(), 2)

    def test_a_person_already_paid_by_the_older_scheme_is_not_paid_again(self):
        c = self.contract()
        Commission.objects.create(user=self.merchant, application=c.source_application, role="merchant",
                                  commission_percent=1, sale_amount=200000, amount=2000)
        self.plan()
        self.activate(c)
        self.assertFalse(CommissionEntry.objects.exists())


class HistoryTests(PlanTestCase):
    def test_changing_the_plan_leaves_earnings_and_terms_alone(self):
        first = self.plan()
        self.activate(self.contract())
        draft = engine.new_version(first, self.admin)
        draft.rules.update(fixed_amount=Decimal("1000"))
        engine.publish(draft, self.admin)
        engine.record_event(PaymentContract.objects.get(), CommissionRule.EVENT_ACTIVATION)
        entry = CommissionEntry.objects.get()
        self.assertEqual((entry.amount, entry.plan_version), (Decimal("5000.00"), 1))
        self.assertIn("MWK 5,000", entry.terms["rule"])

    def test_a_late_activation_uses_the_version_in_force_when_it_was_approved(self):
        first = self.plan()
        CommissionPlan.objects.filter(pk=first.pk).update(effective_from=timezone.localdate() - timedelta(days=10))
        draft = engine.new_version(CommissionPlan.objects.get(pk=first.pk), self.admin)
        draft.rules.update(fixed_amount=Decimal("1000"))
        engine.publish(draft, self.admin)
        self.activate(self.contract(approved=timezone.now() - timedelta(days=3)))
        self.assertEqual(CommissionEntry.objects.get().amount, Decimal("5000.00"))

    def test_entries_cannot_be_edited_or_deleted(self):
        self.plan()
        self.activate(self.contract())
        entry = CommissionEntry.objects.get()
        entry.amount = Decimal("1")
        with self.assertRaises(ValidationError):
            entry.save()
        with self.assertRaises(ValidationError):
            entry.delete()

    def test_corrections_are_new_entries(self):
        self.plan()
        self.activate(self.contract())
        entry = CommissionEntry.objects.get()
        with self.assertRaises(ValueError):
            engine.adjust(self.merchant, "-500", "", self.admin)
        engine.adjust(self.merchant, "-500", "Synthetic correction", self.admin, adjusts=entry)
        self.assertEqual(engine.summary(self.merchant)["payable"], Decimal("4500.00"))
        with self.assertRaises(ValueError):
            engine.set_status(entry, "paid", by=self.admin)  # no payment reference
        engine.set_status(entry, "paid", by=self.admin, reference="SYN-PAY-1")
        engine.reverse(entry, "Synthetic reversal", self.admin)
        entry.refresh_from_db()
        self.assertEqual((entry.status, entry.amount), ("paid", Decimal("5000.00")))
        self.assertEqual(engine.summary(self.merchant)["payable"], Decimal("-5500.00"))
        with self.assertRaises(ValueError):
            engine.reverse(entry, "Again", self.admin)


class PageTests(PlanTestCase):
    def test_each_person_sees_only_their_own_earnings(self):
        self.plan()
        c = self.contract()
        self.activate(c)
        self.client.force_login(self.merchant)
        page = self.client.get(reverse("how_you_earn"))
        self.assertContains(page, "You earn MWK 5,000 for every contract activated")
        self.assertContains(page, c.contract_number)
        self.assertContains(self.client.get(reverse("how_you_earn_statement")), c.contract_number)
        self.client.force_login(self.other)
        self.assertNotContains(self.client.get(reverse("how_you_earn")), c.contract_number)
        self.assertNotContains(self.client.get(reverse("how_you_earn_statement")), c.contract_number)

    def test_no_plan_says_so(self):
        self.client.force_login(self.underwriter)
        self.assertContains(self.client.get(reverse("how_you_earn")), 'data-testid="no-plan"')

    def test_merchants_cannot_open_hq_commission_pages(self):
        plan = self.plan(publish=False)
        self.client.force_login(self.merchant)
        for url in (reverse("hq_commission_plans"), reverse("hq_commission_plan", args=[plan.pk]), reverse("hq_commission_entries")):
            self.assertEqual(self.client.get(url).status_code, 403, url)
            self.assertEqual(self.client.post(url, {"action": "publish"}).status_code, 403, url)

    def test_hq_builds_previews_and_publishes_a_plan(self):
        self.client.force_login(self.admin)
        session = self.client.session
        session[mfa.FRESH_AUTH_KEY] = int(time.time())
        session["tenga_mfa_ok"] = True
        session.save()
        self.client.post(reverse("hq_commission_plans"), {"name": "Test", "beneficiary_type": "merchant"})
        plan = CommissionPlan.objects.get()
        url = reverse("hq_commission_plan", args=[plan.pk])
        self.client.post(url, {"action": "add_rule", "event": "activation", "method": "percent", "percent": "2", "basis": "selling_price"})
        self.assertContains(self.client.get(url, {"price": "200000", "deposit": "40000", "total": "400000"}), "4,000")
        self.client.post(url, {"action": "publish"})
        plan.refresh_from_db()
        self.assertEqual(plan.status, "published")
        self.assertTrue(AuditLog.objects.filter(action="commission_plan_published").exists())
        self.client.post(url, {"action": "add_rule", "event": "activation", "method": "fixed", "fixed_amount": "9"})
        self.assertEqual(plan.rules.count(), 1)  # published plans are not editable
        self.assertEqual(self.client.get(reverse("hq_commission_entries")).status_code, 200)

    def test_the_author_cannot_publish_unless_a_security_admin(self):
        author = self.person("plan-author", "hq")
        plan = self.plan(publish=False)
        CommissionPlan.objects.filter(pk=plan.pk).update(created_by=author)
        self.client.force_login(author)
        session = self.client.session
        session[mfa.FRESH_AUTH_KEY] = int(time.time())
        session["tenga_mfa_ok"] = True
        session.save()
        self.client.post(reverse("hq_commission_plan", args=[plan.pk]), {"action": "publish"})
        plan.refresh_from_db()
        self.assertEqual(plan.status, "draft")
