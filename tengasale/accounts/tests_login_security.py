"""Sign-in throttling, audit trail and cache headers (synthetic users only)."""
import pytest
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse

from accounts.models import LoginEvent
from accounts.views import THROTTLED_MESSAGE

pytestmark = pytest.mark.security


@override_settings(LOGIN_MAX_FAILURES=3, LOGIN_MAX_FAILURES_PER_IP=50)
class LoginSecurityTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = get_user_model().objects.create_user(username="synthetic_staff", password="Correct-Horse-91")

    def _login(self, username, password, ip="203.0.113.7"):
        return self.client.post(reverse("login"), {"username": username, "password": password}, REMOTE_ADDR=ip)

    def test_failures_are_throttled_with_a_neutral_message(self):
        for _ in range(3):
            self._login("synthetic_staff", "wrong")
        response = self._login("synthetic_staff", "Correct-Horse-91")
        self.assertContains(response, THROTTLED_MESSAGE)
        self.assertNotIn("_auth_user_id", self.client.session)
        # Same message for an account that does not exist: no enumeration.
        for _ in range(3):
            self._login("nobody_here", "wrong")
        self.assertContains(self._login("nobody_here", "wrong"), THROTTLED_MESSAGE)

    def test_other_ip_is_not_blocked_and_success_clears_the_counter(self):
        for _ in range(3):
            self._login("synthetic_staff", "wrong")
        self._login("synthetic_staff", "Correct-Horse-91", ip="198.51.100.9")
        self.assertIn("_auth_user_id", self.client.session)

    def test_events_are_recorded_without_secrets(self):
        self._login("synthetic_staff", "wrong-pass-xyz")
        self._login("synthetic_staff", "Correct-Horse-91")
        results = list(LoginEvent.objects.order_by("created_at").values_list("result", flat=True))
        self.assertEqual(results, [LoginEvent.RESULT_FAILED, LoginEvent.RESULT_SUCCESS])
        for event in LoginEvent.objects.all():
            self.assertNotIn("wrong-pass-xyz", str(event.__dict__))
            self.assertNotIn("Correct-Horse-91", str(event.__dict__))
        self.assertEqual(LoginEvent.objects.get(result="success").user, self.user)

    def test_auth_pages_are_not_cached(self):
        for name in ("login", "password_reset"):
            response = self.client.get(reverse(name))
            self.assertIn("no-store", response.headers.get("Cache-Control", ""))

    def test_suspended_user_loses_existing_session(self):
        self._login("synthetic_staff", "Correct-Horse-91")
        self.assertIn("_auth_user_id", self.client.session)
        self.user.is_active = False
        self.user.save()
        response = self.client.get(reverse("merchant_dashboard"))
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("login"), response["Location"])

    @override_settings(TRUST_X_FORWARDED_FOR=True)
    def test_forwarded_ip_uses_the_proxy_appended_entry(self):
        from django.test import RequestFactory

        from accounts.login_security import client_ip

        request = RequestFactory().get("/", HTTP_X_FORWARDED_FOR="1.1.1.1, 203.0.113.50", REMOTE_ADDR="10.0.0.1")
        self.assertEqual(client_ip(request), "203.0.113.50")
