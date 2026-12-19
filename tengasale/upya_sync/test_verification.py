from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings

from .client import Page, UpyaAuthError, UpyaUnavailable
from .models import UpyaConnectionCheck
from .verification import run_check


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
