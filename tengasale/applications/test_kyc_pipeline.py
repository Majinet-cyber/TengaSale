"""Brief §8: what is stored is upright, landscape for ID, portrait for the
customer photo, unmirrored, metadata-free, and never a raw unreadable upload.
All images are synthetic ("SAMPLE — NOT VALID")."""
import io
import logging
import shutil
import tempfile

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from PIL import Image

from accounts.utils import assign_role
from applications.kyc_fixtures import (
    CARD_SIZE, FACE_SIZE, MARKER, as_camera_stored, encode, synthetic_card, synthetic_face, upload,
)
from applications.kyc_utils import KYCImageError, process_kyc_upload
from applications.models import FinancingApplication


def reopen(content_file):
    content_file.seek(0)
    return Image.open(io.BytesIO(content_file.read()))


def marker_is_top_left(image):
    r, g, b = image.convert("RGB").getpixel((5, 5))
    far = image.convert("RGB").getpixel((image.width - 5, image.height - 5))
    near_marker = abs(r - MARKER[0]) < 40 and g < 90 and b < 90
    return near_marker and far != image.convert("RGB").getpixel((5, 5))


class ProcessKYCUploadTests(TestCase):
    def test_every_exif_orientation_is_applied_exactly_once(self):
        upright = synthetic_card("front")
        for orientation in range(1, 9):
            with self.subTest(orientation=orientation):
                stored = as_camera_stored(upright, orientation)
                out = reopen(process_kyc_upload(upload("cam.jpg", stored, exif_orientation=orientation), "id_front_image"))
                self.assertEqual(out.size, CARD_SIZE)
                self.assertTrue(marker_is_top_left(out), "stored ID is rotated or mirrored")
                self.assertNotIn(0x0112, out.getexif())

    def test_untagged_canvas_export_is_not_rotated_again(self):
        out = reopen(process_kyc_upload(upload("canvas.jpg", synthetic_card()), "id_back_image"))
        self.assertEqual(out.size, CARD_SIZE)
        self.assertTrue(marker_is_top_left(out))

    def test_customer_photo_stays_portrait_and_unmirrored(self):
        for orientation in (1, 2, 6, 8):
            with self.subTest(orientation=orientation):
                stored = as_camera_stored(synthetic_face(), orientation)
                out = reopen(process_kyc_upload(upload("face.jpg", stored, exif_orientation=orientation), "customer_face_image"))
                self.assertEqual(out.size, FACE_SIZE)
                self.assertTrue(marker_is_top_left(out))

    def test_sideways_or_portrait_id_is_refused_not_rotated(self):
        sideways = synthetic_card().transpose(Image.Transpose.ROTATE_90)
        with self.assertRaisesMessage(KYCImageError, "Hold the card horizontally"):
            process_kyc_upload(upload("side.jpg", sideways), "id_front_image")

    def test_landscape_customer_photo_is_refused(self):
        with self.assertRaisesMessage(KYCImageError, "must be upright"):
            process_kyc_upload(upload("wide.jpg", synthetic_card()), "customer_face_image")

    def test_unreadable_content_raises_instead_of_storing_the_raw_upload(self):
        bogus = SimpleUploadedFile("front.jpg", b"not an image at all", content_type="image/jpeg")
        with self.assertRaisesMessage(KYCImageError, "not a photo Tenga can read"):
            process_kyc_upload(bogus, "id_front_image")

    def test_unsupported_format_is_explained(self):
        buffer = io.BytesIO()
        synthetic_card().save(buffer, format="GIF")
        gif = SimpleUploadedFile("front.gif", buffer.getvalue(), content_type="image/gif")
        with self.assertRaisesMessage(KYCImageError, "not supported"):
            process_kyc_upload(gif, "id_front_image")

    def test_unknown_slot_and_oversize_are_refused(self):
        with self.assertRaises(KYCImageError):
            process_kyc_upload(upload("x.jpg", synthetic_card()), "signature_image")
        big = upload("big.jpg", synthetic_card())
        big.size = 16 * 1024 * 1024
        with self.assertRaisesMessage(KYCImageError, "larger than 15 MB"):
            process_kyc_upload(big, "id_front_image")

    def test_gps_and_camera_metadata_are_stripped_and_name_is_random(self):
        exif = Image.Exif()
        exif[0x010F] = "SyntheticCam"
        exif[0x8825] = {1: "S", 2: (13.0, 57.0, 0.0)}
        buffer = io.BytesIO()
        synthetic_card().save(buffer, format="JPEG", exif=exif.tobytes())
        tagged = SimpleUploadedFile("Jane Doe national id.jpg", buffer.getvalue(), content_type="image/jpeg")
        out_file = process_kyc_upload(tagged, "id_front_image")
        self.assertNotIn("Jane", out_file.name)
        self.assertEqual(dict(reopen(out_file).getexif()), {})

    def test_png_with_transparency_is_flattened(self):
        rgba = synthetic_card().convert("RGBA")
        out = reopen(process_kyc_upload(upload("front.png", rgba, fmt="PNG"), "id_front_image"))
        self.assertEqual(out.mode, "RGB")


@override_settings(MEDIA_ROOT=tempfile.mkdtemp(prefix="tenga-kyc-test-"))
class SaveImageEndpointTests(TestCase):
    def setUp(self):
        self.merchant = get_user_model().objects.create_user(username="kyc-merchant", password="test-pass-123")
        assign_role(self.merchant, "merchant")
        self.client.force_login(self.merchant)
        self.app = FinancingApplication.objects.create(created_by=self.merchant, customer_name="Synthetic Customer")
        self.url = reverse("kyc_save_image", args=[self.app.id])

    @classmethod
    def tearDownClass(cls):
        from django.conf import settings
        shutil.rmtree(settings.MEDIA_ROOT, ignore_errors=True)
        super().tearDownClass()

    def post(self, field, file, **extra):
        return self.client.post(self.url, {"field": field, "image": file, **extra})

    def test_stored_file_reopens_landscape_after_a_camera_rotation_tag(self):
        stored = as_camera_stored(synthetic_card(), 6)
        response = self.post("id_front_image", upload("cam.jpg", stored, exif_orientation=6))
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual((response.json()["width"], response.json()["height"]), CARD_SIZE)
        self.app.refresh_from_db()
        with self.app.id_front_image.open("rb") as handle:
            saved = Image.open(handle)
            saved.load()
        self.assertGreater(saved.width, saved.height)
        self.assertTrue(marker_is_top_left(saved))

    def test_rejected_photo_keeps_the_previous_one(self):
        self.post("id_back_image", upload("back.jpg", synthetic_card("back")))
        self.app.refresh_from_db()
        before = self.app.id_back_image.name
        response = self.post("id_back_image", upload("bad.jpg", synthetic_face()))
        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.json()["ok"])
        self.app.refresh_from_db()
        self.assertEqual(self.app.id_back_image.name, before)

    def test_late_older_retake_cannot_overwrite_a_newer_one(self):
        self.assertEqual(self.post("id_front_image", upload("new.jpg", synthetic_card()), capture_seq="5").status_code, 200)
        self.app.refresh_from_db()
        newer = self.app.id_front_image.name
        late = self.post("id_front_image", upload("old.jpg", synthetic_card()), capture_seq="4")
        self.assertEqual(late.status_code, 409)
        self.app.refresh_from_db()
        self.assertEqual(self.app.id_front_image.name, newer)

    def test_logs_never_contain_media_urls_or_filenames(self):
        with self.assertLogs("tengasale.applications", level=logging.INFO) as logs:
            self.post("customer_face_image", upload("Jane Doe.jpg", synthetic_face()))
        text = "\n".join(logs.output)
        self.assertNotIn("/media/", text)
        self.assertNotIn("Jane", text)
        self.assertNotIn(".jpg", text)

    def test_other_merchant_cannot_save_into_the_application(self):
        other = get_user_model().objects.create_user(username="kyc-other", password="test-pass-123")
        assign_role(other, "merchant")
        self.client.force_login(other)
        response = self.post("id_front_image", upload("x.jpg", synthetic_card()))
        self.assertEqual(response.status_code, 404)
