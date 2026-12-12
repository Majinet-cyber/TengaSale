"""Reported defect: blank ID and face previews.

Causes fixed and locked here:
1. A slot that started empty had no <img> to fill, so a first capture hid the
   placeholder and left an empty frame (template now always renders the target).
2. Photos lived on Render's ephemeral filesystem and vanished on redeploy
   (production now stores private uploads in the database).
3. Readiness accepted a filename alone (final submission now opens and decodes).
All images are synthetic.
"""
import io

from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.template.loader import render_to_string
from django.test import TestCase, override_settings
from django.urls import reverse
from PIL import Image

from accounts.utils import assign_role
from applications.flow_helpers import (
    EVIDENCE_CORRUPT, EVIDENCE_MISSING, EVIDENCE_READY, kyc_evidence_problems, kyc_evidence_status,
)
from applications.kyc_fixtures import CARD_SIZE, FACE_SIZE, synthetic_card, synthetic_face, upload
from applications.models import FinancingApplication
from core.models import StoredMedia

DB_STORAGE = {
    "default": {"BACKEND": "core.storage.DatabaseMediaStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}


def user(name, role):
    u = get_user_model().objects.create_user(username=name, password="Synthetic-Pass-2026!")
    assign_role(u, role)
    return u


def decoded(response):
    body = b"".join(response.streaming_content) if response.streaming else response.content
    img = Image.open(io.BytesIO(body))
    img.load()
    return img


@override_settings(STORAGES=DB_STORAGE)
class DurableStorageTests(TestCase):
    def test_saved_file_lives_in_the_database_and_reopens(self):
        name = default_storage.save("kyc/id_front/synthetic.jpg", ContentFile(b"\xff\xd8synthetic"))
        self.assertTrue(StoredMedia.objects.filter(name=name).exists())
        self.assertTrue(default_storage.exists(name))
        with default_storage.open(name) as fh:
            self.assertEqual(fh.read(), b"\xff\xd8synthetic")
        self.assertEqual(default_storage.url(name), "/media/" + name)
        default_storage.delete(name)
        self.assertFalse(default_storage.exists(name))

    def test_names_never_collide(self):
        first = default_storage.save("kyc/faces/a.jpg", ContentFile(b"1"))
        second = default_storage.save("kyc/faces/a.jpg", ContentFile(b"2"))
        self.assertNotEqual(first, second)


@override_settings(STORAGES=DB_STORAGE)
class FirstCaptureToUnderwriterTests(TestCase):
    """Three distinct synthetic images: save, then read back through the same
    permission-checked route the review screens use."""

    def setUp(self):
        self.merchant = user("ev-merchant", "merchant")
        self.app = FinancingApplication.objects.create(created_by=self.merchant, customer_name="Synthetic Evidence")
        self.client.force_login(self.merchant)
        shots = {
            "id_front_image": upload("front.jpg", synthetic_card("front")),
            "id_back_image": upload("back.jpg", synthetic_card("back")),
            "customer_face_image": upload("face.jpg", synthetic_face()),
        }
        self.urls = {}
        for field, file in shots.items():
            res = self.client.post(reverse("kyc_save_image", args=[self.app.id]), {"field": field, "image": file})
            self.assertEqual(res.status_code, 200, res.content)
            self.urls[field] = res.json()["relative_url"]
        self.app.refresh_from_db()

    def test_each_slot_returns_its_own_decodable_image(self):
        sizes = {}
        for field, url in self.urls.items():
            res = self.client.get(url)
            self.assertEqual(res.status_code, 200)
            self.assertIn("no-store", res["Cache-Control"])
            sizes[field] = decoded(res).size
        self.assertEqual(sizes["id_front_image"], CARD_SIZE)
        self.assertEqual(sizes["id_back_image"], CARD_SIZE)
        self.assertEqual(sizes["customer_face_image"], FACE_SIZE)
        self.assertEqual(len(set(self.urls.values())), 3)
        self.assertEqual(kyc_evidence_problems(self.app), [])

    def test_authorised_underwriter_sees_the_same_pictures(self):
        self.client.force_login(user("ev-underwriter", "underwriter"))
        for url in self.urls.values():
            self.assertEqual(self.client.get(url).status_code, 200)

    def test_unrelated_merchant_and_anonymous_are_refused(self):
        self.client.force_login(user("ev-other", "merchant"))
        for url in self.urls.values():
            self.assertEqual(self.client.get(url).status_code, 404)
        self.client.logout()
        res = self.client.get(self.urls["id_front_image"])
        self.assertEqual(res.status_code, 302)
        self.assertIn("/login", res["Location"])

    def test_storage_outage_is_a_retry_not_a_missing_photo(self):
        from unittest import mock

        with mock.patch("core.storage.DatabaseMediaStorage.exists", side_effect=RuntimeError("db down")):
            res = self.client.get(self.urls["id_front_image"])
        self.assertEqual(res.status_code, 503)
        self.assertEqual(res["Retry-After"], "5")


@override_settings(STORAGES=DB_STORAGE)
class EvidenceVerificationTests(TestCase):
    def setUp(self):
        self.app = FinancingApplication.objects.create(created_by=user("ev2", "merchant"), customer_name="Synthetic")

    def test_filename_alone_is_not_evidence(self):
        self.app.id_front_image.name = "kyc/id_front/never-uploaded.jpg"
        self.assertEqual(kyc_evidence_status(self.app.id_front_image), EVIDENCE_MISSING)
        self.assertIn("ID Card Front (retake)", kyc_evidence_problems(self.app))

    def test_corrupt_file_is_reported_separately(self):
        self.app.id_back_image.save("broken.jpg", ContentFile(b"not an image"), save=False)
        self.assertEqual(kyc_evidence_status(self.app.id_back_image), EVIDENCE_CORRUPT)

    def test_real_image_is_ready(self):
        buf = io.BytesIO()
        synthetic_face().save(buf, "JPEG")
        self.app.customer_face_image.save("face.jpg", ContentFile(buf.getvalue()), save=False)
        self.assertEqual(kyc_evidence_status(self.app.customer_face_image), EVIDENCE_READY)


class ReviewCardMarkupTests(TestCase):
    def test_empty_slot_still_has_a_stable_image_target_and_link(self):
        html = render_to_string("includes/kyc_image_review_card.html",
                                {"label": "ID Card Front", "card_type": "id_front", "status": "missing", "retake_step": 1})
        self.assertIn('id="kyc-img-id_front"', html)
        self.assertIn('data-kyc-full="id_front"', html)
        self.assertIn('id="kyc-img-id_front-empty"', html)
        self.assertNotIn('src=""', html)

    def test_face_is_never_cropped(self):
        html = render_to_string("includes/kyc_image_review_card.html",
                                {"label": "Customer photo", "card_type": "selfie", "status": "ready", "image_url": "/media/x.jpg"})
        self.assertIn("kyc-smart-card__img--contain", html)
        self.assertNotIn("img--cover", html)

    def test_capture_script_maps_face_slot_and_decodes_before_showing(self):
        from pathlib import Path

        from django.conf import settings

        js = (Path(settings.BASE_DIR) / "static/js/kyc-capture.js").read_text(encoding="utf-8")
        self.assertIn("customer_face: 'selfie'", js)
        self.assertIn("probe.decode", js)
        self.assertIn("seq < shownSeq[slot.key]", js)


class ProductionStorageDefaultTests(TestCase):
    def test_production_defaults_to_durable_database_storage(self):
        from config import settings as base

        self.assertEqual(base._build_storages(debug=False, testing=False, media="database")["default"]["BACKEND"],
                         "core.storage.DatabaseMediaStorage")
        from pathlib import Path

        from django.conf import settings
        prod = (Path(settings.BASE_DIR) / "config/settings_production.py").read_text(encoding="utf-8")
        self.assertIn('os.environ.get("TENGA_MEDIA_STORAGE", "database")', prod)
