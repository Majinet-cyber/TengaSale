"""Device recognition: IMEI syntax, variant matching, duplicates, provider failure.

All fixtures are synthetic. TACs in the 99xxxxxx range are test-double only
and are not real GSMA allocations. No network access is permitted.
"""

import logging
import socket
from decimal import Decimal
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings

from applications.models import FinancingApplication
from applications.services import device_recognition as dr
from core import operating_mode
from deals.models import DeviceBrand, DeviceDeal
from financing.models import Device


def make_imei(prefix14: str) -> str:
    """Append the Luhn check digit to a 14-digit body."""
    assert len(prefix14) == 14
    for d in "0123456789":
        if dr.luhn_ok(prefix14 + d):
            return prefix14 + d
    raise AssertionError


POP20_A = make_imei("99000201000011")
POP20_B = make_imei("99000201000029")
A17 = make_imei("99000101000037")
SPARK50 = make_imei("99000301000045")
ITEL = make_imei("99000401000052")
INFINIX = make_imei("99000501000060")
UNKNOWN_TAC = make_imei("99000777000078")
TIMEOUT = make_imei("99000901000086")
RATE_LIMITED = make_imei("99000902000094")


class _NoNetwork:
    def __enter__(self):
        def refuse(*a, **k):
            raise AssertionError("Network access attempted during a device-recognition test")

        self._p = mock.patch.object(socket.socket, "connect", refuse)
        self._p.start()
        return self

    def __exit__(self, *exc):
        self._p.stop()


@override_settings(TENGA_OPERATING_MODE="demo", UPYA_ENABLED=False, ENABLE_UPYA=False)
class ImeiSyntaxTests(TestCase):
    def test_luhn_and_length(self):
        self.assertEqual(dr.clean_imei(POP20_A), POP20_A)
        bad = POP20_A[:-1] + str((int(POP20_A[-1]) + 1) % 10)
        self.assertIsNone(dr.clean_imei(bad))
        self.assertIsNone(dr.clean_imei(POP20_A[:14]))
        self.assertIsNone(dr.clean_imei(POP20_A + "0"))

    def test_only_deliberate_separators(self):
        spaced = f"{POP20_A[:2]} {POP20_A[2:8]} {POP20_A[8:14]}-{POP20_A[14]}"
        self.assertEqual(dr.clean_imei(spaced), POP20_A)
        self.assertIsNone(dr.clean_imei("SN" + POP20_A[2:]))
        self.assertIsNone(dr.clean_imei("３" + POP20_A[1:]))  # non-ASCII digit

    def test_leading_zero_kept(self):
        z = make_imei("01234567000001")
        self.assertEqual(dr.clean_imei(z), z)
        self.assertTrue(dr.clean_imei(z).startswith("0"))

    def test_box_label_extraction(self):
        text = f"S/N: R58N12345AB\nIMEI1: {POP20_A}\nIMEI2: {POP20_B}\n"
        got = dr.extract_box_imeis(text)
        self.assertEqual((got["imei1"], got["imei2"]), (POP20_A, POP20_B))

    def test_merged_barcode_rejected(self):
        got = dr.extract_box_imeis(POP20_A + POP20_B)
        self.assertIsNone(got["imei1"])
        self.assertIn("merged_or_invalid", got["rejected"])

    def test_redaction(self):
        self.assertNotIn(POP20_A[:8], dr.redact(POP20_A))
        self.assertTrue(dr.redact(POP20_A).endswith(POP20_A[-4:]))


@override_settings(TENGA_OPERATING_MODE="demo", UPYA_ENABLED=False, ENABLE_UPYA=False)
class RecognitionTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        tecno = DeviceBrand.objects.create(name="TECNO")
        cls.pop20_64 = DeviceDeal.objects.create(brand=tecno, model_name="POP 20", specs="4+64", cash_price=Decimal("300000"))
        cls.pop20_128 = DeviceDeal.objects.create(brand=tecno, model_name="POP 20", specs="4+128", cash_price=Decimal("340000"))
        cls.pop20_pro = DeviceDeal.objects.create(brand=tecno, model_name="POP 20 Pro", specs="4+128", cash_price=Decimal("380000"))
        samsung = DeviceBrand.objects.create(name="Samsung")
        cls.a17 = DeviceDeal.objects.create(brand=samsung, model_name="Galaxy A17", specs="4GB / 128GB", cash_price=Decimal("500000"))

    def recog(self, *a, **k):
        with _NoNetwork():
            return dr.recognise(*a, **k)

    def test_model_matched_needs_storage_confirmation(self):
        r = self.recog(POP20_A, deal=self.pop20_128)
        self.assertEqual(r.status, dr.CONFIRM_VARIANT)
        labels = [c["label"] for c in r.variant_choices]
        self.assertEqual(labels, ["4 GB / 64 GB", "4 GB / 128 GB"])  # Pro excluded

    def test_wrong_storage_variant_is_a_mismatch(self):
        r = self.recog(POP20_A, deal=self.pop20_128, confirmed_storage_gb=64)
        self.assertEqual(r.status, dr.MISMATCH)
        pub = r.to_public_dict()
        self.assertIn("64 GB", pub["device"])
        self.assertIn("128 GB", pub["expected"])

    def test_correct_storage_matches(self):
        r = self.recog(POP20_A, deal=self.pop20_128, confirmed_storage_gb=128)
        self.assertEqual(r.status, dr.MATCHED)
        self.assertEqual(r.identity.label, "TECNO POP 20 · 4 GB / 128 GB")

    def test_pro_is_not_the_same_phone(self):
        r = self.recog(POP20_A, deal=self.pop20_pro, confirmed_storage_gb=128)
        self.assertEqual(r.status, dr.MISMATCH)

    def test_galaxy_prefix_is_decorative(self):
        r = self.recog(A17, deal=self.a17, confirmed_storage_gb=128)
        self.assertEqual(r.status, dr.MATCHED)

    def test_other_brands_recognised_without_deal(self):
        for imei, brand in ((SPARK50, "TECNO"), (ITEL, "itel"), (INFINIX, "Infinix")):
            r = self.recog(imei)
            self.assertEqual(r.identity.brand, brand)
            self.assertEqual(r.status, dr.CONFIRM_VARIANT)

    def test_unknown_and_unavailable(self):
        self.assertEqual(self.recog(UNKNOWN_TAC, deal=self.pop20_128).status, dr.UNKNOWN)
        self.assertEqual(self.recog(TIMEOUT, deal=self.pop20_128).status, dr.UNAVAILABLE)
        self.assertEqual(self.recog(RATE_LIMITED, deal=self.pop20_128).status, dr.UNAVAILABLE)

    def test_verified_stock_supplies_variant(self):
        Device.objects.create(brand="TECNO", model="POP 20 4+128", imei_1=UNKNOWN_TAC,
                              purchase_cost=Decimal("1"), selling_price=Decimal("1"))
        r = self.recog(UNKNOWN_TAC, deal=self.pop20_128)
        self.assertEqual(r.status, dr.MATCHED)
        self.assertEqual(r.identity.source, "stock")

    def test_same_imei_in_both_slots_rejected(self):
        self.assertEqual(self.recog(POP20_A, POP20_A).status, dr.INVALID)

    def test_duplicate_in_either_slot_and_swapped(self):
        user = get_user_model().objects.create_user("m1", password="x")
        FinancingApplication.objects.create(created_by=user, status="approved",
                                            imei_number=POP20_A, imei_number_2=POP20_B)
        self.assertEqual(self.recog(POP20_B, POP20_A).status, dr.DUPLICATE)
        self.assertEqual(self.recog(POP20_B).status, dr.DUPLICATE)

    def test_drafts_and_closed_cases_do_not_reserve(self):
        user = get_user_model().objects.create_user("m2", password="x")
        FinancingApplication.objects.create(created_by=user, status="rejected", imei_number=POP20_A)
        self.assertNotEqual(self.recog(POP20_A).status, dr.DUPLICATE)

    def test_public_dict_has_no_full_identifier(self):
        r = self.recog(POP20_A, deal=self.pop20_128, confirmed_storage_gb=64)
        self.assertNotIn(POP20_A, str(r.to_public_dict()))

    def test_no_identifier_in_logs(self):
        with self.assertLogs("applications.services.device_recognition", level=logging.INFO) as cm:
            self.recog(TIMEOUT, deal=self.pop20_128)
        self.assertFalse(any(TIMEOUT in line or TIMEOUT[:8] in line for line in cm.output))


class OperatingModeTests(TestCase):
    @override_settings(TENGA_OPERATING_MODE="", UPYA_ENABLED=False, ENABLE_UPYA=False)
    def test_blank_mode_is_local_never_demo(self):
        self.assertEqual(operating_mode.current_mode(), "local")
        self.assertFalse(operating_mode.is_demo())

    @override_settings(TENGA_OPERATING_MODE="", UPYA_ENABLED=False, ENABLE_UPYA=True, UPYA_API_KEY="")
    def test_live_deployment_keeps_local_flow_until_connected_is_explicit(self):
        self.assertEqual(operating_mode.current_mode(), "local")
        self.assertTrue(operating_mode.manual_completion_allowed())

    @override_settings(TENGA_OPERATING_MODE="demo", ENABLE_UPYA=True, UPYA_ENABLED=True)
    def test_conflicting_configuration_is_an_error(self):
        ids = [i.id for i in operating_mode.operating_mode_checks(None)]
        self.assertIn("core.E102", ids)

    @override_settings(TENGA_OPERATING_MODE="connected", IMEI_PROVIDER_LOOKUPS_ENABLED=True,
                       IMEI_CHECK_API_KEY="", IMEI_CHECK_SERVICE_ID="svc")
    def test_missing_key_means_provider_unavailable_not_success(self):
        with _NoNetwork():
            with self.assertRaises(dr.ProviderUnavailable):
                dr.ImeiCheckProvider().lookup(POP20_A)

    @override_settings(TENGA_OPERATING_MODE="connected", UPYA_WRITES_ENABLED=False)
    def test_upya_writes_start_disabled(self):
        self.assertFalse(operating_mode.upya_writes_allowed())

    def test_settings_have_no_literal_imei_secret(self):
        import pathlib

        src = (pathlib.Path(__file__).resolve().parents[1] / "config" / "settings.py").read_text()
        self.assertIn('os.environ.get("IMEI_CHECK_API_KEY", "")', src)
        self.assertIn('os.environ.get("IMEI_CHECK_USERNAME", "")', src)


@override_settings(TENGA_OPERATING_MODE="demo", UPYA_ENABLED=False, ENABLE_UPYA=False)
class CaptureImeiViewTests(TestCase):
    """Demo story: right model, wrong storage → stopped; correct unit → bound."""

    @classmethod
    def setUpTestData(cls):
        from accounts.utils import assign_role

        cls.merchant = get_user_model().objects.create_user("merchant_dm", password="pw-test-123")
        assign_role(cls.merchant, "merchant")
        cls.other = get_user_model().objects.create_user("merchant_other", password="pw-test-123")
        assign_role(cls.other, "merchant")
        tecno = DeviceBrand.objects.create(name="TECNO")
        cls.deal = DeviceDeal.objects.create(brand=tecno, model_name="POP 20", specs="4+128", cash_price=Decimal("340000"))
        DeviceDeal.objects.create(brand=tecno, model_name="POP 20", specs="4+64", cash_price=Decimal("300000"))

    def setUp(self):
        self.app = FinancingApplication.objects.create(
            created_by=self.merchant, status="approved", deal=self.deal,
            customer_name="Thoko Phiri", customer_phone="991000001", national_id="TS000001",
        )
        self.client.force_login(self.merchant)
        self.url = reverse_lazy_capture(self.app.id)

    def post(self, **data):
        base = {"deal_id": self.deal.id, "locking_provider": "TengaSale PayGo", "locking_confirmation_status": "confirmed"}
        base.update(data)
        with _NoNetwork():
            return self.client.post(self.url, base)

    def test_wrong_storage_is_stopped_then_correct_unit_binds(self):
        r = self.post(imei_number=POP20_A, confirmed_storage_gb="64")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "You can&#x27;t continue this sale")
        self.assertContains(r, "Request a different deal")
        html = r.content.decode()
        result = html[html.index('id="dm-result"'):html.index('id="dm-form"')]
        self.assertNotIn(POP20_A, result)  # the result card never echoes the identifier
        self.app.refresh_from_db()
        self.assertEqual(self.app.status, "approved")
        self.assertFalse(self.app.device_reservations.exists())

        r = self.post(imei_number=POP20_B, confirmed_storage_gb="128")
        self.assertEqual(r.status_code, 302)
        self.app.refresh_from_db()
        self.assertEqual(self.app.status, "device_locked")
        self.assertEqual(self.app.imei_number, POP20_B)
        self.assertEqual(self.app.device_reservations.filter(released_at__isnull=True).count(), 1)

    def test_storage_must_be_confirmed(self):
        r = self.post(imei_number=POP20_A)
        self.assertContains(r, "Confirm storage")
        self.app.refresh_from_db()
        self.assertEqual(self.app.status, "approved")

    def test_direct_post_with_bad_checksum_refused(self):
        bad = POP20_A[:-1] + str((int(POP20_A[-1]) + 1) % 10)
        r = self.post(imei_number=bad, confirmed_storage_gb="128")
        self.assertContains(r, "So close!")  # refused, with a one-tap correction offered
        self.app.refresh_from_db()
        self.assertEqual(self.app.status, "approved")

    def test_stale_deal_refused(self):
        r = self.post(imei_number=POP20_A, confirmed_storage_gb="128", deal_id="999999")
        self.assertContains(r, "deal changed")

    def test_second_case_cannot_bind_same_phone_in_swapped_slot(self):
        self.post(imei_number=POP20_A, imei_number_2=POP20_B, confirmed_storage_gb="128")
        other = FinancingApplication.objects.create(created_by=self.merchant, status="approved", deal=self.deal)
        with _NoNetwork():
            r = self.client.post(reverse_lazy_capture(other.id), {
                "deal_id": self.deal.id, "imei_number": POP20_B, "imei_number_2": POP20_A,
                "confirmed_storage_gb": "128", "locking_provider": "TengaSale PayGo",
                "locking_confirmation_status": "confirmed",
            })
        self.assertContains(r, "already in use")
        other.refresh_from_db()
        self.assertEqual(other.status, "approved")

    def test_reservation_constraint_blocks_concurrent_bind(self):
        """Even if both requests pass the pre-check, the DB constraint wins."""
        from applications.models import DeviceIdentifierReservation

        other = FinancingApplication.objects.create(created_by=self.merchant, status="approved", deal=self.deal)
        DeviceIdentifierReservation.objects.create(identifier=POP20_A, application=other)
        with mock.patch.object(dr, "find_identifier_conflict", return_value=None):
            with self.assertRaises(dr.BindingRefused) as cm:
                with _NoNetwork():
                    dr.bind_device(self.app, imei1=POP20_A, confirmed_storage_gb=128)
        self.assertEqual(cm.exception.status, dr.DUPLICATE)

    def test_other_merchant_cannot_open_case(self):
        self.client.force_login(self.other)
        r = self.client.get(self.url)
        self.assertIn(r.status_code, (403, 404))

    def test_ajax_lookup_is_safe(self):
        with _NoNetwork():
            r = self.client.post(reverse_lazy_verify(self.app.id), {"imei": POP20_A, "confirmed_storage_gb": "64"})
        body = r.json()
        self.assertEqual(body["status"], "mismatch")
        self.assertNotIn(POP20_A, r.content.decode())
        self.assertNotIn("raw", r.content.decode())
        self.app.refresh_from_db()
        self.assertEqual(self.app.imei_number, "")  # lookup never binds


def reverse_lazy_capture(app_id):
    from django.urls import reverse

    return reverse("capture_imei", args=[app_id])


def reverse_lazy_verify(app_id):
    from django.urls import reverse

    return reverse("verify_imei_ajax", args=[app_id])


@override_settings(TENGA_OPERATING_MODE="demo", UPYA_ENABLED=False, ENABLE_UPYA=False)
class WrongBrandTests(TestCase):
    """The user's case: an itel scanned against a TECNO POP 20 deal."""

    @classmethod
    def setUpTestData(cls):
        tecno = DeviceBrand.objects.create(name="TECNO")
        cls.deal = DeviceDeal.objects.create(brand=tecno, model_name="POP 20", specs="4+128", cash_price=Decimal("340000"))

    def test_message_names_the_actual_phone(self):
        with _NoNetwork():
            r = dr.recognise(ITEL, deal=self.deal)
        self.assertEqual(r.status, dr.MISMATCH)
        self.assertEqual(
            r.message,
            "This is an itel A80, not a TECNO POP 20 · 4 GB / 128 GB. You can't continue this sale with this phone.",
        )

    def test_binding_refused(self):
        user = get_user_model().objects.create_user("wb_m", password="x")
        app = FinancingApplication.objects.create(created_by=user, status="approved", deal=self.deal)
        with _NoNetwork():
            with self.assertRaises(dr.BindingRefused) as cm:
                dr.bind_device(app, imei1=ITEL, confirmed_storage_gb=128)
        self.assertEqual(cm.exception.status, dr.MISMATCH)
        app.refresh_from_db()
        self.assertEqual(app.status, "approved")
        self.assertEqual(app.imei_number, "")


class _Resp:
    def __init__(self, status, payload):
        self.status_code = status
        self._payload = payload

    def json(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


@override_settings(TENGA_OPERATING_MODE="connected", IMEI_MODEL_LOOKUP_ENABLED=True,
                   IMEI_MODEL_LOOKUP_KEY="test-key", UPYA_ENABLED=True, ENABLE_UPYA=True)
class OnlineModelLookupTests(TestCase):
    """Documented IMEICheck model-lookup contract, mocked (no real IMEIs, no network)."""

    @classmethod
    def setUpTestData(cls):
        tecno = DeviceBrand.objects.create(name="TECNO")
        cls.deal = DeviceDeal.objects.create(brand=tecno, model_name="POP 20", specs="4+128", cash_price=Decimal("340000"))

    def lookup(self, resp):
        with mock.patch("requests.get", return_value=resp) as g:
            out = dr.ImeiCheckModelLookupProvider().lookup(POP20_A)
        params = g.call_args.kwargs["params"]
        self.assertEqual(params["format"], "json")
        self.assertEqual(params["imei"], POP20_A)
        return out

    def test_succes_parses_structured_fields_only(self):
        ident = self.lookup(_Resp(200, {
            "status": "succes", "result": "<b>Brand: itel</b><script>x</script>",
            "object": {"brand": "itel", "model": "A671L", "name": "A80"},
        }))
        self.assertEqual((ident.brand, ident.model, ident.model_code), ("itel", "A80", "A671L"))

    def test_other_status_is_not_success(self):
        self.assertIsNone(self.lookup(_Resp(200, {"status": "success", "object": {"brand": "itel", "name": "A80"}})))
        self.assertIsNone(self.lookup(_Resp(200, {"status": "failed"})))

    def test_rate_limit_and_errors_are_unavailable(self):
        for resp in (_Resp(429, {}), _Resp(500, {}), _Resp(200, ValueError("html"))):
            with mock.patch("requests.get", return_value=resp):
                with self.assertRaises(dr.ProviderUnavailable):
                    dr.ImeiCheckModelLookupProvider().lookup(POP20_A)

    def test_timeout_is_unavailable(self):
        import requests

        with mock.patch("requests.get", side_effect=requests.Timeout()):
            with self.assertRaises(dr.ProviderUnavailable):
                dr.ImeiCheckModelLookupProvider().lookup(POP20_A)

    def test_online_itel_blocks_pop20_sale_with_attribution(self):
        resp = _Resp(200, {"status": "succes", "object": {"brand": "itel", "model": "A671L", "name": "A80"}})
        with mock.patch("requests.get", return_value=resp):
            r = dr.recognise(POP20_A, deal=self.deal)
        self.assertEqual(r.status, dr.MISMATCH)
        self.assertTrue(r.message.startswith("This is an itel A80, not a TECNO POP 20"))
        self.assertEqual(r.to_public_dict()["attribution"], "Source: imeicheck.com")

    @override_settings(TENGA_OPERATING_MODE="demo", UPYA_ENABLED=False, ENABLE_UPYA=False)
    def test_never_called_in_demo(self):
        with mock.patch("requests.get") as g:
            with _NoNetwork():
                dr.recognise(POP20_A, deal=self.deal)
        g.assert_not_called()

    @override_settings(IMEI_MODEL_LOOKUP_KEY="")
    def test_missing_key_is_unavailable_not_success(self):
        with mock.patch("requests.get") as g:
            r = dr.recognise(UNKNOWN_TAC, deal=self.deal)
        g.assert_not_called()
        self.assertIn(r.status, (dr.UNKNOWN, dr.UNAVAILABLE))


@override_settings(TENGA_OPERATING_MODE="", UPYA_ENABLED=False, ENABLE_UPYA=False)
class LocalModeMerchantConfirmTests(TestCase):
    """Live default: no lookup configured must not block every sale."""

    @classmethod
    def setUpTestData(cls):
        from accounts.utils import assign_role

        cls.m = get_user_model().objects.create_user("lm_m", password="pw-test-123")
        assign_role(cls.m, "merchant")
        tecno = DeviceBrand.objects.create(name="TECNO")
        cls.deal = DeviceDeal.objects.create(brand=tecno, model_name="POP 20", specs="4+128", cash_price=Decimal("340000"))

    def setUp(self):
        self.app = FinancingApplication.objects.create(created_by=self.m, status="approved", deal=self.deal)
        self.client.force_login(self.m)

    def post(self, **extra):
        data = {"deal_id": self.deal.id, "imei_number": POP20_A, "confirmed_storage_gb": "128",
                "locking_provider": "TengaSale PayGo", "locking_confirmation_status": "confirmed"}
        data.update(extra)
        with _NoNetwork():
            return self.client.post(reverse_lazy_capture(self.app.id), data)

    def test_unknown_phone_offers_merchant_confirmation(self):
        r = self.post()
        self.assertContains(r, "We couldn&#x27;t confirm this model")
        self.assertContains(r, 'data-testid="merchant-confirm-btn"')
        self.app.refresh_from_db()
        self.assertEqual(self.app.status, "approved")

    def test_merchant_confirmation_binds_and_flags_for_hq(self):
        r = self.post(merchant_confirmed="1")
        self.assertEqual(r.status_code, 302)
        self.app.refresh_from_db()
        self.assertEqual(self.app.status, "device_locked")
        self.assertFalse(self.app.imei_verified)
        self.assertEqual(self.app.imei_verification_reason, dr.MERCHANT_CONFIRMED_REASON)
        self.assertTrue(self.app.device_reservations.filter(released_at__isnull=True).exists())
        from dashboard.today import today_at_a_glance
        rows = {r["key"]: r for r in today_at_a_glance()["attention"]}
        self.assertEqual(rows["confirmed"]["count"], 1)

    def test_merchant_confirmation_needs_matching_storage(self):
        self.post(merchant_confirmed="1", confirmed_storage_gb="64")
        self.app.refresh_from_db()
        self.assertEqual(self.app.status, "approved")

    def test_identified_wrong_phone_can_never_be_merchant_confirmed(self):
        Device.objects.create(brand="itel", model="A80 4+128", imei_1=POP20_B,
                              purchase_cost=Decimal("1"), selling_price=Decimal("1"))
        self.post(imei_number=POP20_B, merchant_confirmed="1")
        self.app.refresh_from_db()
        self.assertEqual(self.app.status, "approved")


class FriendlyChecksumTests(TestCase):
    def test_luhn_fix_suggests_the_right_last_digit(self):
        self.assertEqual(dr.luhn_fix("990008888888889"), "990008888888885")
        self.assertEqual(dr.luhn_fix("990008888888885"), "")   # already valid
        self.assertEqual(dr.luhn_fix("12345"), "")             # not 15 digits

    @override_settings(TENGA_OPERATING_MODE="demo", UPYA_ENABLED=False, ENABLE_UPYA=False)
    def test_screen_offers_one_tap_fix_and_never_auto_applies(self):
        from accounts.utils import assign_role

        m = get_user_model().objects.create_user("fx_m", password="pw-test-123")
        assign_role(m, "merchant")
        deal = DeviceDeal.objects.create(brand=DeviceBrand.objects.create(name="Samsung"), model_name="Galaxy A17",
                                         specs="4+128", cash_price=Decimal("500000"))
        app = FinancingApplication.objects.create(created_by=m, status="approved", deal=deal)
        self.client.force_login(m)
        with _NoNetwork():
            r = self.client.post(reverse_lazy_capture(app.id), {"deal_id": deal.id, "imei_number": "990008888888889"})
        self.assertContains(r, "So close!")
        self.assertContains(r, 'data-use-imei="990008888888885"')
        app.refresh_from_db()
        self.assertEqual(app.status, "approved")
        self.assertEqual(app.imei_number, "")
