from datetime import timedelta
from unittest import mock

from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.utils import assign_role
from applications.models import ApplicationCorrection, FinancingApplication
from commissions.models import Commission
from django.contrib.auth import get_user_model

from .models import MomentumEvent, MomentumRules
from .services import summary, sync

NOW = timezone.now()


def records(*pairs, waiting=0):
    """Stand in for the verified-record reader; its own rules are tested below."""
    return mock.patch("momentum.services.verified_records", return_value=({p: NOW for p in pairs}, waiting))


class MomentumTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("mo_m", password="pw-test-123")
        assign_role(self.user, "merchant")
        self.app = FinancingApplication.objects.create(created_by=self.user, status="submitted", customer_name="Sample A")

    def test_submitting_earns_nothing(self):
        self.assertEqual(sync(self.user), 0)
        self.assertFalse(MomentumEvent.objects.exists())

    def test_each_verified_record_is_awarded_once(self):
        with records((self.app.pk, "activation")):
            sync(self.user)
            sync(self.user)
        self.assertEqual(MomentumEvent.objects.count(), 1)

    def test_award_is_voided_and_restored_with_its_record(self):
        with records((self.app.pk, "activation")):
            sync(self.user)
        with records():
            self.assertEqual(summary(self.user)["points"], 0)
        with records((self.app.pk, "activation")):
            self.assertEqual(summary(self.user)["points"], MomentumRules.current().activation_points)

    def test_unconfirmed_deposit_waits_instead_of_counting(self):
        from contracts.models import Contract

        contract = Contract(application=self.app, deposit_paid=True, completed_at=NOW)
        with mock.patch("momentum.services._completed_contracts", return_value=[contract]), \
             mock.patch("momentum.services.is_demo", return_value=False):
            self.assertEqual(sync(self.user), 1)
        self.assertFalse(MomentumEvent.objects.exists())

    def test_points_never_create_money(self):
        with records((self.app.pk, "activation"), (self.app.pk, "clean_application")):
            sync(self.user)
        self.assertFalse(Commission.objects.exists())
        self.assertFalse(any(f.name in ("amount", "payout") for f in MomentumEvent._meta.get_fields()))

    def test_levels_must_rise_from_zero(self):
        for levels in ([], [{"name": "A", "points": 5}], [{"name": "A", "points": 0}, {"name": "B", "points": 0}]):
            with self.assertRaises(ValidationError):
                MomentumRules(levels=levels).clean()

    def test_pages_and_hq_rules_permission(self):
        self.client.force_login(self.user)
        self.assertContains(self.client.get(reverse("momentum")), "Explorer")
        self.assertNotEqual(self.client.get(reverse("hq_momentum_rules")).status_code, 200)
