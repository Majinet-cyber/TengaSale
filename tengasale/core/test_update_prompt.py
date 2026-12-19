"""Version transitions using the real Tenga shells and an isolated release endpoint."""
from importlib.util import find_spec
import os
from pathlib import Path
from types import SimpleNamespace
from unittest import skipUnless
from urllib.parse import urlsplit

from django.conf import settings
from django.template.loader import render_to_string
from django.test import SimpleTestCase, override_settings


OLD = {"version": "1.2.0", "build": "build0000001"}
NEW = {"version": "1.2.1", "build": "build0000002", "has_notes": True, "notes": ["Refresh when ready."]}


def shell(template, release):
    user = SimpleNamespace(is_authenticated=True, username="test", first_name="Test")
    request = SimpleNamespace(user=user, GET={}, resolver_match=SimpleNamespace(url_name="merchant_dashboard"))
    return render_to_string(template, {
        "app_version": release["version"], "app_build": release["build"],
        "request": request, "csrf_token": "synthetic", "is_business_hours": True, "current_tengasale_role": "merchant",
    })


class UpdateShellTests(SimpleTestCase):
    def test_staff_and_customer_shells_include_one_checker_and_reopen_action(self):
        for template in ("base/base.html", "public/shell.html"):
            with self.subTest(template=template):
                html = shell(template, OLD)
                self.assertEqual(html.count("js/tenga-update"), 1)
                self.assertIn("data-tenga-update-open hidden", html)
                self.assertIn('name="tenga-build" content="build0000001"', html)


@skipUnless(find_spec("playwright"), "Install Playwright and Chromium to test deployment transitions")
@override_settings(STATIC_URL="/static/", STORAGES={
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
})
class UpdatePromptTests(SimpleTestCase):
    def setUp(self):
        from playwright.sync_api import sync_playwright

        self.html = {r["build"]: shell("portal/search.html", r) for r in (OLD, NEW)}
        self.release = OLD
        self.page_build = OLD["build"]
        self.visits = []
        self.checks = 0
        pw = sync_playwright().start()
        self.addCleanup(pw.stop)
        binary = os.environ.get("CHROMIUM_BIN") or pw.chromium.executable_path
        if not Path(binary).is_file():
            self.skipTest("Install Playwright Chromium or set CHROMIUM_BIN")
        browser = pw.chromium.launch(executable_path=binary)
        self.addCleanup(browser.close)
        context = browser.new_context(viewport={"width": 320, "height": 568}, has_touch=True, is_mobile=True)
        self.addCleanup(context.close)
        self.page = context.new_page()
        self.page.set_default_timeout(6000)
        self.page.route("**/*", self.serve)
        self.page.goto("https://tenga.test/pay/?tab=plans#main")
        self.notice = self.page.locator('[data-testid="update-notice"]')

    def serve(self, route):
        request = route.request
        path = urlsplit(request.url).path
        if path == "/pay/":
            self.visits.append(request.method)
            return route.fulfill(body=self.html[self.page_build], content_type="text/html")
        if path == "/api/app-version/":
            self.checks += 1
            if not self.release:
                return route.fulfill(status=503)
            return route.fulfill(json=self.release, headers={"Cache-Control": "no-store"})
        if path.startswith("/static/"):
            root = (Path(settings.BASE_DIR) / "static").resolve()
            asset = (root / path.removeprefix("/static/")).resolve()
            if asset.is_relative_to(root) and asset.suffix in (".js", ".css") and asset.is_file():
                return route.fulfill(path=asset)
        return route.abort()

    def check(self):
        self.page.evaluate("window.__tengaUpdate.check(true)")

    def test_new_release_later_and_confirmed_refresh(self):
        self.check()
        self.assertFalse(self.notice.is_visible())
        self.release = NEW
        self.check()
        self.assertFalse(self.notice.is_visible())
        # Returning to the app used to delay the second check for five minutes.
        self.page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        self.notice.wait_for()
        self.assertEqual(self.notice.locator("strong").inner_text(), "A new version of Tenga is available.")
        # The notice names no version number, so a rollback never reads as an "older" update.
        self.assertNotIn("1.2.1", self.notice.inner_text())
        self.assertEqual(self.notice.locator("[data-update-refresh]").inner_text(), "Refresh")
        self.assertTrue(self.page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
        self.page.click("[data-update-notes]")
        self.assertIn("Refresh when ready.", self.page.locator("dialog").inner_text())
        self.page.click("dialog button")
        self.page.click("[data-update-later]")
        self.check()
        self.assertFalse(self.notice.is_visible())
        self.page.click("[data-tenga-update-open]")
        self.assertEqual(self.visits, ["GET"])
        self.page_build = NEW["build"]
        self.page.click("[data-update-refresh]")
        self.page.wait_for_selector('[data-testid="update-done"]')
        self.assertEqual(self.page.url, "https://tenga.test/pay/?tab=plans#main")
        self.assertEqual(self.visits, ["GET", "GET"])
        self.assertIn("Updated to Tenga v1.2.1", self.page.locator('[data-testid="update-done"]').inner_text())
        self.check()
        self.assertFalse(self.notice.is_visible())

    def test_no_reload_while_work_is_in_progress(self):
        self.release = NEW
        self.check()
        self.check()
        self.page.evaluate("document.body.classList.add('kyc-camera-open')")
        self.assertFalse(self.notice.is_visible())
        self.assertTrue(self.page.evaluate("window.__tengaUpdate.isBusy()"))
        self.page.evaluate("document.body.classList.remove('kyc-camera-open')")
        self.page.evaluate("document.querySelector('main').dataset.updateGuard='payment-in-progress'")
        self.assertTrue(self.page.evaluate("window.__tengaUpdate.isBusy()"))
        self.assertFalse(self.notice.is_visible())
        self.page.evaluate("delete document.querySelector('main').dataset.updateGuard")
        self.page.fill("[data-testid=payment-search]", "synthetic")
        self.page.click("[data-update-refresh]")
        self.assertIn("Finish or save", self.notice.inner_text())
        self.assertEqual(self.visits, ["GET"])
        self.assertEqual(self.page.input_value("[data-testid=payment-search]"), "synthetic")
        self.assertNotIn("synthetic", self.page.evaluate("JSON.stringify(sessionStorage)"))

    def test_network_errors_and_rolling_back_do_not_raise_false_prompts(self):
        for release in (NEW, None, NEW, OLD, OLD):
            self.release = release
            self.check()
            self.assertFalse(self.notice.is_visible())
        self.release = NEW
        self.check()
        self.check()
        self.assertEqual(self.notice.count(), 1)
        self.release = OLD
        self.check()
        self.assertFalse(self.notice.is_visible())
        self.assertEqual(self.visits, ["GET"])

    def test_reconnect_and_refresh_leave_other_tab_in_place(self):
        other = self.page.context.new_page()
        self.addCleanup(other.close)
        other.route("**/*", self.serve)
        other.goto("https://tenga.test/pay/")
        other.fill("[data-testid=payment-search]", "in progress")
        self.check()
        self.release = NEW
        self.page.evaluate("window.dispatchEvent(new Event('online'))")
        self.notice.wait_for(timeout=8500)
        self.assertEqual(self.notice.count(), 1)
        self.page_build = NEW["build"]
        self.page.click("[data-update-refresh]")
        self.page.wait_for_selector('[data-testid="update-done"]')
        self.assertEqual(other.input_value("[data-testid=payment-search]"), "in progress")
        self.assertTrue(other.evaluate("window.__tengaUpdate.isBusy()"))
        self.assertEqual(self.visits, ["GET", "GET", "GET"])
