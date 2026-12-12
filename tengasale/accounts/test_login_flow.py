"""Sign-in must never end on Django's bare "403 CSRF verification failed"."""
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse


class StaleLoginFormTests(TestCase):
    def setUp(self):
        self.client = Client(enforce_csrf_checks=True)
        get_user_model().objects.create_user("synthetic_staff", password="Synthetic-Pass-123")

    def test_stale_token_on_login_redirects_to_fresh_form_with_note(self):
        response = self.client.post(reverse("login"), {
            "username": "synthetic_staff", "password": "Synthetic-Pass-123",
            "csrfmiddlewaretoken": "outdated-token", "next": "/tengasale/hq/"})
        self.assertEqual(response.status_code, 302)
        self.assertIn("/accounts/login/?expired=1", response["Location"])
        self.assertIn("next=%2Ftengasale%2Fhq%2F", response["Location"])
        page = self.client.get(response["Location"])
        self.assertContains(page, 'data-testid="login-expired"')
        self.assertNotContains(page, "Synthetic-Pass-123")

    def test_foreign_next_is_dropped(self):
        response = self.client.post(reverse("login"), {"csrfmiddlewaretoken": "x", "next": "https://evil.example/"})
        self.assertNotIn("evil", response["Location"])

    def test_fresh_form_signs_in(self):
        page = self.client.get(reverse("login"))
        token = page.cookies["csrftoken"].value
        response = self.client.post(reverse("login"), {"username": "synthetic_staff", "password": "Synthetic-Pass-123", "csrfmiddlewaretoken": token})
        self.assertEqual(response.status_code, 302)
        self.assertNotIn("/accounts/login/", response["Location"])

    def test_other_pages_get_branded_expired_page(self):
        response = self.client.post(reverse("logout"), {"csrfmiddlewaretoken": "x"})
        self.assertEqual(response.status_code, 403)
        self.assertContains(response, "This page had expired", status_code=403)
        self.assertNotContains(response, "CSRF verification failed", status_code=403)


class SharedPublicShellTests(TestCase):
    def test_login_and_pay_use_the_same_dark_shell_with_loading_state(self):
        for name in ("login", "portal_search"):
            html = Client().get(reverse(name)).content.decode()
            self.assertIn('class="tp ', html, name)
            self.assertIn("tenga-public.css", html, name)
            self.assertIn("tenga-safe-submit.js", html, name)
            self.assertIn("data-loading-text", html, name)
            self.assertNotIn("TengaSale", html, name)

    def test_service_worker_never_caches_form_pages(self):
        sw = (Path(settings.BASE_DIR) / "static/sw.js").read_text(encoding="utf-8")
        self.assertIn('const OFFLINE_HTML_PATHS = ["/", OFFLINE_URL];', sw)
        self.assertIn("mayCacheHtml(url)", sw)
        self.assertNotIn('const CACHE_VERSION = "v1.0.4"', sw)

    def test_spinner_applies_to_every_post_form(self):
        js = (Path(settings.BASE_DIR) / "static/js/tenga-safe-submit.js").read_text(encoding="utf-8")
        self.assertIn('(form.method || "").toLowerCase() === "post"', js)
        self.assertIn("ts-spinner", js)
