"""Credit automation: routing, shadow, live, limits, policy versions, access. Synthetic records only."""
import time
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts import mfa
from accounts.utils import assign_role
from applications.models import FinancingApplication
from commissions.models import Commission
from core.models import AuditLog
from deals.models import DeviceBrand, DeviceDeal
from portal.models import PaymentContract
from risk import automation
from risk.models import AutomatedAssessment, AutomationChange, AutomationControl, CreditPolicy, FraudCheck

User = get_user_model()


class Base(TestCase):
    def setUp(self):
        cache.clear()
        self.admin = User.objects.create_superuser("cr-admin", "c@example.invalid", "test-pass-123")
        self.merchant = User.objects.create_user("cr-merchant", password="test-pass-123")
        assign_role(self.merchant, "merchant")
        self.brand = DeviceBrand.objects.create(name="SynBrand")
        self.deal = DeviceDeal.objects.create(brand=self.brand, model_name="Syn One", specs="64GB", cash_price=200000,
                                              deposit_percent=20, is_active=True)
        self.n = 0

    def policy(self, **kw):
        data = dict(income_basis="declared", max_repayment_percent=30, min_deposit_percent=15, max_contract_value=500000,
                    max_customer_exposure=600000, max_days_late=3)
        data.update(kw)
        draft = automation.new_draft(self.admin)
        for k, v in data.items():
            setattr(draft, k, v)
        draft.save()
        draft.eligible_brands.set([self.brand])
        return automation.publish(draft, self.admin, "Synthetic policy")

    def control(self, **kw):
        AutomationControl.current()
        AutomationControl.objects.filter(pk=1).update(**{"routing_percent": 100, **kw})

    def submit(self, **kw):
        self.n += 1
        data = dict(created_by=self.merchant, customer_name="Synthetic Person", national_id=f"SYN{self.n:05d}",
                    customer_phone=f"88{self.n:07d}", deal=self.deal, kyc_status="approved", agreed_to_terms=True,
                    customer_face_image="syn/f.jpg", id_front_image="syn/a.jpg", id_back_image="syn/b.jpg",
                    exact_monthly_income=300000, selected_cash_price=200000, selected_deposit_percent=20,
                    calculated_deposit_amount=40000, calculated_total_loan=400000, calculated_monthly_payment=60000,
                    calculated_daily_payment=2000, term_months=6)
        data.update(kw)
        app = FinancingApplication.objects.create(**data)
        with self.captureOnCommitCallbacks(execute=True):
            app.submit()
        app.refresh_from_db()
        return app

    def record(self, app):
        return AutomatedAssessment.objects.get(application=app)


class RoutingTests(Base):
    def test_default_is_shadow_at_70_percent(self):
        c = AutomationControl.current()
        self.assertEqual((c.mode, c.routing_percent, c.paused), ("shadow", 70, False))

    def test_share_decides_the_route_not_the_result(self):
        self.policy()
        for percent in (0, 50, 70, 100):
            self.control(routing_percent=percent)
            app = self.submit()
            self.assertEqual(self.record(app).automatic_route, automation.bucket_for(app) < percent)
        self.control(routing_percent=100)
        poor = self.submit(exact_monthly_income=70000)
        self.assertEqual(self.record(poor).result, "refer")

    def test_buckets_spread_evenly_and_never_move(self):
        apps = [FinancingApplication(application_number=f"TSM-TEST-{i}") for i in range(2000)]
        share = sum(automation.bucket_for(a) < 70 for a in apps) / 2000
        self.assertAlmostEqual(share, 0.70, delta=0.04)
        self.assertEqual(automation.bucket_for(apps[0]), automation.bucket_for(apps[0]))

    def test_manual_and_paused_assess_nothing(self):
        self.policy()
        self.control(mode="manual")
        self.assertEqual(self.record(self.submit()).result, "not_assessed")
        self.control(mode="shadow", paused=True)
        self.assertIn("paused", self.record(self.submit()).reason)

    def test_one_record_per_submission_and_a_new_one_after_correction(self):
        self.control()
        app = self.submit()
        automation.on_submission(app.pk)
        self.assertEqual(AutomatedAssessment.objects.count(), 1)
        app.status = "sent_back"
        app.save()
        with self.captureOnCommitCallbacks(execute=True):
            app.submit()
        self.assertEqual(AutomatedAssessment.objects.count(), 2)

    def test_a_crash_leaves_the_application_for_a_person(self):
        self.control()
        with patch("risk.automation.assess", side_effect=RuntimeError("boom")):
            self.policy()
            app = self.submit()
        self.assertEqual(app.status, "pending_review")


class PolicyTests(Base):
    def failed(self, app):
        return {c["key"] for c in self.record(app).checks if not c["passed"]}

    def test_without_a_policy_everything_needs_a_person(self):
        self.control()
        self.assertEqual(self.record(self.submit()).result, "refer")

    def test_a_clean_application_meets_the_policy(self):
        self.policy()
        self.control()
        r = self.record(self.submit())
        self.assertEqual((r.result, self.failed(r.application)), ("meets", set()))

    def test_each_limit_refers(self):
        self.policy()
        self.control()
        for key, change in {
            "affordability": {"exact_monthly_income": 150000}, "deposit": {"selected_deposit_percent": 10},
            "amount": {"calculated_total_loan": 550000}, "identity": {"kyc_status": "pending_review"},
            "evidence": {"agreed_to_terms": False}, "income": {"exact_monthly_income": 0},
        }.items():
            self.assertIn(key, self.failed(self.submit(**change)), key)

    def test_verified_income_needs_a_person_to_confirm_it(self):
        self.policy(income_basis="verified")
        self.control()
        self.assertEqual(self.failed(self.submit()), {"income"})

    def test_existing_contracts_count_towards_exposure_and_fraud(self):
        self.policy()
        self.control()
        PaymentContract.objects.create(customer_name="Synthetic Person", customer_phone="881234567", customer_national_id="SAME0001",
                                       total_amount=300000, daily_price=2000, status="active", analytics_days_late=9)
        failed = self.failed(self.submit(national_id="SAME0001"))
        self.assertTrue({"exposure", "fraud", "history"} <= failed, failed)

    def test_a_blocked_fraud_check_refers(self):
        self.policy()
        app = FinancingApplication.objects.create(created_by=self.merchant, customer_name="Syn", national_id="BLOCK001", customer_phone="889999999")
        FraudCheck.objects.create(application=app, resolution_status="blocked", risk_level="block")
        checks = {c["key"]: c["passed"] for c in automation.assess(app, automation.current_policy())}
        self.assertFalse(checks["fraud"])

    def test_records_hold_no_personal_data(self):
        self.policy()
        self.control()
        app = self.submit()
        text = str(self.record(app).checks)
        for secret in (app.customer_name, app.national_id, app.customer_phone, "300000", "300,000"):
            self.assertNotIn(secret, text)

    def test_versions_are_frozen_and_old_decisions_keep_theirs(self):
        first = self.policy()
        self.control()
        app = self.submit()
        self.policy(max_contract_value=100000)
        first.refresh_from_db()
        self.assertEqual((first.status, self.record(app).policy_id, self.record(app).result), ("retired", first.pk, "meets"))
        first.max_days_late = 99
        with self.assertRaises(ValidationError):
            first.save()
        with self.assertRaises(ValidationError):
            self.record(app).save()
        with self.assertRaises(ValidationError):
            self.record(app).delete()

    def test_an_incomplete_policy_cannot_be_published(self):
        with self.assertRaisesMessage(ValueError, "Set these first"):
            automation.publish(automation.new_draft(self.admin), self.admin, "x")


class ShadowAndLiveTests(Base):
    LIMITS = dict(daily_approval_limit=1, daily_value_limit=1000000, portfolio_limit=5000000)

    def test_shadow_never_decides(self):
        self.policy()
        self.control()
        app = self.submit()
        self.assertEqual((self.record(app).result, app.status, app.reviewed_at), ("meets", "pending_review", None))

    def test_live_needs_server_authorisation_policy_and_limits(self):
        with self.assertRaisesMessage(ValueError, "Live cannot be switched on"):
            automation.change_control(self.admin, "x", mode="live")
        with override_settings(CREDIT_AUTOMATION_LIVE_ALLOWED=True):
            self.assertEqual(len(automation.live_blockers()), 2)
            self.policy()
            automation.change_control(self.admin, "x", mode="live", **self.LIMITS)
        self.assertEqual(AutomationControl.current().mode, "live")

    def test_removing_server_authorisation_stops_live_at_once(self):
        self.policy()
        self.control(mode="live", **self.LIMITS)
        self.assertEqual(self.submit().status, "pending_review")

    @override_settings(CREDIT_AUTOMATION_LIVE_ALLOWED=True)
    def test_live_approves_only_what_qualifies_and_names_no_reviewer(self):
        self.policy()
        self.control(mode="live", **self.LIMITS)
        self.assertEqual(self.submit(exact_monthly_income=70000).status, "pending_review")
        good = self.submit()
        self.assertEqual((good.status, good.reviewed_by), ("approved", None))
        self.assertFalse(Commission.objects.filter(application=good, role="manager").exists())
        self.assertTrue(AuditLog.objects.filter(action="credit_automatic_approval", object_id=str(good.pk)).exists())
        over = self.submit()  # the daily limit is one
        self.assertEqual(over.status, "pending_review")
        self.assertIn("reached", self.record(over).reason)

    @override_settings(CREDIT_AUTOMATION_LIVE_ALLOWED=True)
    def test_value_and_portfolio_limits(self):
        self.policy()
        self.control(mode="live", daily_approval_limit=9, daily_value_limit=700000, portfolio_limit=5000000)
        self.assertEqual(self.submit().status, "approved")
        self.assertEqual(self.submit().status, "pending_review")
        self.control(mode="live", daily_approval_limit=9, daily_value_limit=9000000, portfolio_limit=700000)
        self.assertEqual(self.submit().status, "pending_review")

    @override_settings(CREDIT_AUTOMATION_LIVE_ALLOWED=True)
    def test_pause_stops_work_already_queued(self):
        self.policy()
        self.control(mode="live", **self.LIMITS)
        app = FinancingApplication.objects.create(created_by=self.merchant, status="pending_review", submitted_at=timezone.now())
        automation.change_control(self.admin, "pause", paused=True)
        automation.on_submission(app.pk)
        app.refresh_from_db()
        self.assertEqual(app.status, "pending_review")


class PageTests(Base):
    def login(self, user, fresh=True):
        self.client.force_login(user)
        session = self.client.session
        session["tenga_mfa_ok"] = True
        if fresh:
            session[mfa.FRESH_AUTH_KEY] = int(time.time())
        session.save()
        self.url = reverse("hq_auto_approval")

    def test_merchants_and_underwriters_are_refused(self):
        self.login(self.merchant)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(self.client.post(self.url, {"action": "pause"}).status_code, 403)
        self.assertFalse(AutomationControl.current().paused)

    def test_change_needs_a_reason_and_is_recorded(self):
        self.login(self.admin)
        self.client.post(self.url, {"action": "route", "mode": "shadow", "percent": "50"})
        self.assertEqual(AutomationControl.current().routing_percent, 70)
        self.client.post(self.url, {"action": "route", "mode": "shadow", "percent": "101", "reason": "x"})
        self.assertEqual(AutomationControl.current().routing_percent, 70)
        self.client.post(self.url, {"action": "route", "mode": "shadow", "percent": "50", "reason": "Smaller trial"})
        change = AutomationChange.objects.get()
        self.assertEqual((change.before["routing_percent"], change.after["routing_percent"], change.reason, change.changed_by),
                         (70, 50, "Smaller trial", self.admin))

    def test_pause_works_without_a_password_check_but_resume_does_not(self):
        self.login(self.admin, fresh=False)
        self.client.post(self.url, {"action": "pause"})
        self.assertTrue(AutomationControl.current().paused)
        self.client.post(self.url, {"action": "resume", "reason": "ok"})
        self.assertTrue(AutomationControl.current().paused)

    def test_live_cannot_be_posted_while_locked(self):
        self.login(self.admin)
        self.client.post(self.url, {"action": "route", "mode": "live", "percent": "70", "reason": "x", "confirm": "APPROVE LIVE"})
        self.assertEqual(AutomationControl.current().mode, "shadow")

    def test_policy_is_drafted_and_published_from_the_page(self):
        self.login(self.admin)
        self.client.post(self.url, {"action": "save_policy", "income_basis": "declared", "max_repayment_percent": "30",
                                    "min_deposit_percent": "15", "max_contract_value": "500,000", "max_customer_exposure": "600000",
                                    "max_days_late": "3", "brands": [str(self.brand.pk)]})
        self.client.post(self.url, {"action": "publish", "reason": "First policy"})
        self.assertEqual(automation.current_policy().max_contract_value, Decimal("500000"))
        self.control()
        app = self.submit()
        page = self.client.get(self.url)
        self.assertContains(page, app.application_number)
        self.assertNotContains(page, app.national_id)
        self.assertContains(page, "Too early to compare")
