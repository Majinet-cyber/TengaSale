"""Run with manage.py test applications.test_capture_browser and Playwright Chromium.

Synthetic camera and in-memory requests only. Set CHROMIUM_BIN to use a local
browser instead of the Playwright download.
"""
from importlib.util import find_spec
from io import BytesIO
import os
from pathlib import Path
import re
from types import SimpleNamespace
from unittest import skipUnless
from urllib.parse import urlsplit

from django.conf import settings
from django.template.loader import render_to_string
from django.test import SimpleTestCase
from django.urls import reverse
from PIL import Image

from .forms import KYCForm
from .models import FinancingApplication


@skipUnless(find_spec("playwright"), "Install Playwright for the browser checks")
class CaptureBrowserTests(SimpleTestCase):
    def test_capture_confirmation_and_saved_preview(self):
        from playwright.sync_api import sync_playwright

        app = FinancingApplication(pk=7, application_number="TS-TEST")
        user = SimpleNamespace(is_authenticated=True, username="test", first_name="Test")
        request = SimpleNamespace(user=user, GET={}, resolver_match=SimpleNamespace(url_name="kyc_capture"))
        html = render_to_string("applications/kyc.html", {
            "app": app, "form": KYCForm(instance=app), "request": request,
            "current_tengasale_role": "merchant", "csrf_token": "test",
        })
        save_path = reverse("kyc_save_image", args=[app.pk])
        with sync_playwright() as pw:
            binary = os.environ.get("CHROMIUM_BIN") or pw.chromium.executable_path
            if not Path(binary).is_file():
                self.skipTest("Install Chromium for Playwright or set CHROMIUM_BIN")
            browser = pw.chromium.launch(executable_path=binary)
            try:
                for width, height in ((320, 568), (667, 375), (390, 844), (1366, 768)):
                    with self.subTest(width=width, height=height):
                        page = browser.new_page(viewport={"width": width, "height": height},
                                                is_mobile=True, has_touch=True)
                        try:
                            self.check_flow(page, width, height, html, save_path)
                        finally:
                            page.close()
            finally:
                browser.close()

    def check_flow(self, page, width, height, html, save_path):
        uploads = {}
        failures = []
        assets = (Path(settings.BASE_DIR) / "static").resolve()

        def respond(route):
            request = route.request
            path = urlsplit(request.url).path
            if path == "/capture-test":
                return route.fulfill(body=html, content_type="text/html")
            if path == save_path and request.method == "POST":
                body = request.post_data_buffer
                key = re.search(br'filename="(\w+)\.jpg"', body)[1].decode()
                uploads[key] = body[body.index(b"\xff\xd8"):body.rindex(b"\xff\xd9") + 2]
                return route.fulfill(json={"ok": True, "preview_url": f"/preview/{key}.jpg"})
            if path.startswith("/preview/"):
                key = Path(path).stem
                if width == 320 and key == "customer_face" and not failures:
                    failures.append(key)
                    return route.fulfill(status=503)
                return route.fulfill(body=uploads[key], content_type="image/jpeg")
            if path.startswith("/static/"):
                asset = (assets / path.removeprefix("/static/")).resolve()
                if asset.is_relative_to(assets) and asset.suffix in (".js", ".css") and asset.is_file():
                    return route.fulfill(path=asset)
            return route.abort()

        def visible_box(selector):
            box = page.locator(selector).bounding_box()
            self.assertIsNotNone(box, selector)
            for axis, size, limit in (("x", "width", width), ("y", "height", height)):
                self.assertGreater(box[size], 0)
                self.assertGreaterEqual(box[axis], -1)
                self.assertLessEqual(box[axis] + box[size], limit + 1, selector)
            return box

        page.set_default_timeout(6000)
        page.route("**/*", respond)
        page.goto("https://tenga.test/capture-test")
        page.evaluate("""() => {
            // Reproduce the old scrolling, transformed application container.
            const main = document.querySelector("main");
            main.style.transform = 'translateZ(0)';
            main.style.paddingTop = '550px';
            const canvas = document.createElement('canvas');
            canvas.width = 1920;
            canvas.height = 1440;
            const ctx = canvas.getContext('2d');
            setInterval(() => {
                ctx.fillStyle = '#007f88';
                ctx.fillRect(0, 0, 1920, 1440);
                ctx.fillStyle = 'white';
                ctx.font = '44px sans-serif';
                ctx.fillText('Test', 925, 730);
            }, 50);
            navigator.mediaDevices.getUserMedia = async () => canvas.captureStream(15);
            navigator.mediaDevices.enumerateDevices = async () => [{kind:'videoinput'}, {kind:'videoinput'}];
        }""")
        for slot in ("id_front", "id_back", "customer_face"):
            face = slot == "customer_face"
            page.click(f'[data-slot="{slot}"] [data-open-camera]')
            page.wait_for_selector("[data-shutter]:enabled")
            guide = visible_box("[data-guide]")
            shutter = visible_box("[data-shutter]")
            self.assertAlmostEqual(guide["width"] / guide["height"], 1 if face else 1.586, delta=.02)
            page.mouse.wheel(0, 400)
            page.evaluate("() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
            self.assertEqual(visible_box("[data-shutter]"), shutter)
            self.assertEqual(visible_box("[data-guide]"), guide)
            self.assertTrue(guide["y"] + guide["height"] <= shutter["y"]
                            or guide["x"] + guide["width"] <= shutter["x"])
            page.click("[data-shutter]")
            page.wait_for_selector("#kyc-check:not([hidden])")
            preview = visible_box("[data-check-canvas]")
            visible_box("[data-use]")
            if face:
                self.assertAlmostEqual(preview["width"], preview["height"], delta=2)
            for check in page.locator("[data-confirm-item]:visible input").all():
                check.check()
            page.click("[data-use]")
            page.wait_for_selector("#kyc-check", state="hidden")
            with Image.open(BytesIO(uploads[slot])) as photo:
                photo.load()
                if face:
                    self.assertGreater(photo.height, photo.width)
                else:
                    self.assertGreater(photo.width, photo.height)

        if width == 320:
            page.click('[data-kyc-try="selfie"]')
            self.assertEqual(failures, ["customer_face"])
        page.wait_for_selector('[data-kyc-frame="selfie"][data-state="ready"] img:visible')
        for selector in ('[data-kyc-frame="selfie"]', '[data-kyc-frame="selfie"] img', '.kyc-preview--portrait img'):
            if selector.startswith("."):
                page.click('[data-step-dot="customer_face"] button')
            w, h, radius = page.locator(selector).evaluate(
                "e => [e.offsetWidth, e.offsetHeight, getComputedStyle(e).borderRadius]")
            self.assertGreater(w, 120)
            self.assertEqual(w, h)
            self.assertEqual(radius, "50%")
        self.assertFalse(page.evaluate('document.querySelector(".app-shell").inert'))
        self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
