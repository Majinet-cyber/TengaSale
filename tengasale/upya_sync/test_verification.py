import time
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from django.urls import reverse

from accounts import mfa
from accounts.utils import assign_role
from core.models import AuditLog

from . import services
from .client import Page, UpyaAuthError, UpyaUnavailable
from .models import UpyaConnectionCheck
from .verification import run_check, setup_hints


class FakeClient:
    def __init__(self, failures=None):
        self.failures, self.asked = failures or {}, []

    def count(self, name):
        self.asked.append(name)
        if name in self.failures:
            raise self.failures[name]
        return 3

    def search_page(self, name, per_page):
        return Page(data=[], page=1, pages=1, total=self.count(name))


class VerificationTests(TestCase):
    def test_verified_only_when_every_required_collection_answers(self):
        self.assertTrue(run_check(client=FakeClient()).ok)
        denied = UpyaAuthError("No permission.", status=403, code="PERMISSION")
        check = run_check(client=FakeClient({"payments": denied}))
        self.assertFalse(check.ok)
        self.assertEqual(check.results["payments"]["code"], "PERMISSION")
        self.assertTrue(check.results["products"]["ok"])  # one refusal does not hide the rest

    def test_optional_collections_do_not_block(self):
        self.assertTrue(run_check(client=FakeClient({"commissions": UpyaUnavailable("HTTP 400", status=400)})).ok)

    def test_a_refused_sign_in_is_asked_once(self):
        fake = FakeClient({"contracts": UpyaAuthError("Refused.", status=401, code="AUTHENTICATION")})
        self.assertFalse(run_check(client=fake).ok)
        self.assertEqual(fake.asked, ["contracts"])

    @override_settings(UPYA_MANAGE_USERNAME="", UPYA_MANAGE_PASSWORD="")
    def test_the_deploy_check_never_fails_the_build(self):
        call_command("upya_verify", trigger="deploy", verbosity=0)
        self.assertEqual(UpyaConnectionCheck.objects.get().results["contracts"]["code"], "NOT_CONFIGURED")
        with self.assertRaises(CommandError):
            call_command("upya_verify")


LOGIN = dict(UPYA_MANAGE_USERNAME="api@example.invalid", UPYA_MANAGE_PASSWORD="synthetic-pass")
REFUSED = {"contracts": UpyaAuthError("Refused.", status=401, code="AUTHENTICATION")}


@override_settings(**LOGIN)
class IntegrationCentreTests(TestCase):
    def setUp(self):
        self.hq = get_user_model().objects.create_superuser("upya-hq", "u@example.invalid", "test-pass-123")
        self.client.force_login(self.hq)
        session = self.client.session
        session[mfa.FRESH_AUTH_KEY] = int(time.time())
        session["tenga_mfa_ok"] = True
        session.save()

    def page(self):
        return self.client.get(reverse("upya_health")).content.decode()

    def test_a_saved_login_is_not_called_connected(self):
        body = self.page()
        self.assertIn("Connection not tested", body)
        self.assertNotIn("Connected and up to date", body)

    def test_a_refused_login_is_explained_without_secrets(self):
        run_check(client=FakeClient(REFUSED))
        body = self.page()
        self.assertIn("Upya refuses Tenga&#x27;s login", body)
        self.assertIn('data-testid="support-request"', body)
        self.assertNotIn("synthetic-pass", body)
        self.assertNotIn("api@example.invalid", body)

    def test_verified_with_nothing_copied_is_not_up_to_date(self):
        run_check(client=FakeClient())
        with patch("upya_sync.views.refresh_if_due"):
            self.assertIn("Connection verified, nothing copied yet", self.page())

    def test_testing_the_connection_is_hq_only_and_audited(self):
        with patch("upya_sync.views.run_check", side_effect=lambda **kw: run_check(client=FakeClient(REFUSED), **kw)):
            self.client.post(reverse("upya_test"))
            self.assertEqual(AuditLog.objects.filter(action="upya_connection_tested").count(), 1)
            merchant = get_user_model().objects.create_user("upya-m", password="test-pass-123")
            assign_role(merchant, "merchant")
            self.client.force_login(merchant)
            self.assertEqual(self.client.post(reverse("upya_test")).status_code, 403)
        self.assertEqual(UpyaConnectionCheck.objects.count(), 1)

    def test_login_shape_hints_never_reveal_the_value(self):
        with override_settings(UPYA_MANAGE_USERNAME="someone", UPYA_MANAGE_PASSWORD='"synthetic-pass"\n'):
            hints = " ".join(setup_hints())
        self.assertNotIn("email", hints)  # Upya usernames need not be email addresses
        self.assertIn("line break", hints)
        self.assertNotIn("someone", hints)
        self.assertNotIn("synthetic-pass", hints)


@override_settings(**LOGIN)
class AutoRefreshTests(TestCase):
    def test_runs_only_after_a_successful_check_and_not_too_often(self):
        run_check(client=FakeClient(REFUSED))
        self.assertIsNone(services.refresh_if_due())
        run_check(client=FakeClient())
        with patch("upya_sync.services.threading.Thread") as thread, self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(services.refresh_if_due().trigger, "auto")
            self.assertIsNone(services.refresh_if_due())
        self.assertEqual(thread.call_count, 1)
