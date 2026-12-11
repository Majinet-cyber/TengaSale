"""USSD journey, events callback and payment-intent worker."""
from datetime import timedelta
from decimal import Decimal
from unittest.mock import Mock, patch
from urllib.parse import urlencode

from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from communications.models import SMSLog
from integrations.upya.dto import UpyaPaymentOption
from integrations.upya.exceptions import UpyaCustomerNotFound, UpyaTimeout

from .models import AirtelTransaction, USSDEvent, USSDPaymentIntent, USSDSession, USSDSessionLog
from .ussd import MSG_NO_ACCOUNT, MSG_PAY_UNAVAILABLE, MSG_TOO_MANY, MSG_UNAVAILABLE, MSG_UPYA_DOWN, ROOT_MENU

CALLER = "+265990870616"
TOKEN = "test-callback-token-123"
SERVICE = "*384*34#"

USSD_SETTINGS = dict(
    USSD_ENABLED=True,
    USSD_SERVICE_CODE=SERVICE,
    AFRICASTALKING_CALLBACK_TOKEN=TOKEN,
    AFRICASTALKING_CALLBACK_IPS=[],
    USSD_LOOKUP_RATE_LIMIT=100,
    USSD_BALANCE_RATE_LIMIT=5,
    USSD_FAILED_LOOKUP_LIMIT=3,
    USSD_REFERENCE_RATE_LIMIT=10,
    SMS_ENABLED=False,
)


def holder_option(**overrides):
    values = dict(
        contract_number="TG-1234", mobile="265990870616", balance=Decimal("785000"),
        expected_payment=Decimal("24500"), minimum_payment=Decimal("5000"), unit_status="ENABLED",
        customer_first_name="Jane", customer_last_name="Banda",
    )
    values.update(overrides)
    return UpyaPaymentOption(**values)


@override_settings(**USSD_SETTINGS)
class USSDJourneyTests(TestCase):
    def setUp(self):
        self.accounts = Mock()
        self.accounts.get_account_summary.return_value = holder_option()
        self.accounts.get_contracts_for_customer.return_value = []
        patcher = patch("payments.api_views.TengaUssdService")
        service_class = patcher.start()
        from payments.ussd import TengaUssdService

        service_class.return_value = TengaUssdService(account_service=self.accounts)
        self.addCleanup(patcher.stop)

    def post(self, text, session_id="sess-1", phone=CALLER, token=TOKEN, service=SERVICE):
        url = reverse("ussd_callback") + (f"?token={token}" if token is not None else "")
        return self.client.post(
            url,
            data=urlencode({"sessionId": session_id, "serviceCode": service, "phoneNumber": phone, "text": text, "networkCode": "65001"}),
            content_type="application/x-www-form-urlencoded",
        )

    def body(self, response):
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "text/plain; charset=utf-8")
        return response.content.decode()

    # ── menu and callback controls ───────────────────────────────────────
    def test_root_menu_is_exact(self):
        self.assertEqual(self.body(self.post("")), "CON " + ROOT_MENU)
        self.assertEqual(ROOT_MENU, "TENGA\n1. Kulipila / Pay\n2. Account yanga / Balance")

    def test_missing_or_wrong_token_reveals_nothing(self):
        for token in (None, "wrong"):
            self.assertEqual(self.body(self.post("2*TG-1234", session_id=f"s-{token}", token=token)), "END " + MSG_UNAVAILABLE)
        self.accounts.get_account_summary.assert_not_called()

    @override_settings(AFRICASTALKING_CALLBACK_TOKEN="", AFRICASTALKING_CALLBACK_IPS=[], DEBUG=False)
    def test_no_callback_control_configured_fails_closed_in_production(self):
        self.assertEqual(self.body(self.post("", token=None)), "END " + MSG_UNAVAILABLE)

    @override_settings(USSD_ENABLED=False)
    def test_disabled(self):
        self.assertEqual(self.body(self.post("")), "END " + MSG_UNAVAILABLE)

    def test_wrong_service_code_rejected(self):
        self.assertEqual(self.body(self.post("", service="*384*99#")), "END Invalid USSD request.")

    def test_session_is_bound_to_the_caller(self):
        self.post("", session_id="bound")
        response = self.body(self.post("2", session_id="bound", phone="+265881234567"))
        self.assertTrue(response.startswith("END "))
        self.assertNotIn("Balance", response)

    def test_expired_session_ends(self):
        self.post("", session_id="old")
        USSDSession.objects.filter(session_id="old").update(expires_at=timezone.now() - timedelta(seconds=1))
        self.assertIn("Session ended", self.body(self.post("2", session_id="old")))

    def test_invalid_option(self):
        self.assertTrue(self.body(self.post("9")).startswith("END "))

    def test_log_is_redacted_and_correlated(self):
        self.post("")
        log = USSDSessionLog.objects.get()
        self.assertNotIn("0870616", log.phone_number)
        self.assertEqual(log.outcome, "root")
        self.assertTrue(log.correlation_id)
        self.assertEqual(log.correlation_id, USSDSession.objects.get().correlation_id)

    # ── balance ──────────────────────────────────────────────────────────
    def test_balance_for_the_holder_shows_upya_values_and_queues_one_sms(self):
        self.assertEqual(self.body(self.post("2")), "CON Lowetsani nambala ya akaunti:\nEnter account number:")
        response = self.body(self.post("2*tg-1234"))
        self.assertTrue(response.startswith("END TENGA"))
        self.assertIn("MWK 785,000", response)
        self.assertIn("MWK 24,500", response)
        self.assertIn("As of", response)
        self.assertLessEqual(len(response), 182)
        self.accounts.get_account_summary.assert_called_with("TG-1234")
        # A provider retry of the same step: same answer, no second lookup or SMS.
        again = self.body(self.post("2*tg-1234"))
        self.assertEqual(again, response)
        self.assertEqual(self.accounts.get_account_summary.call_count, 1)
        sms = SMSLog.objects.get(purpose=SMSLog.PURPOSE_BALANCE)
        self.assertEqual(sms.phone_number, CALLER)
        self.assertIn("785,000", sms.message)
        self.assertIn("As of", sms.message)
        self.assertEqual(sms.dedupe_key, "ussd-balance:sess-1")

    def test_balance_not_shown_to_someone_else_and_message_matches_unknown(self):
        self.accounts.get_account_summary.return_value = holder_option(mobile="265881111111")
        other = self.body(self.post("2*TG-1234", session_id="a"))
        self.accounts.get_account_summary.side_effect = UpyaCustomerNotFound()
        unknown = self.body(self.post("2*TG-9999", session_id="b"))
        self.assertEqual(other, "END " + MSG_NO_ACCOUNT)
        self.assertEqual(unknown, other)
        self.assertNotIn("785", other)
        self.assertFalse(SMSLog.objects.exists())

    def test_holder_found_through_subscriber_lookup_when_option_has_no_mobile(self):
        self.accounts.get_account_summary.return_value = holder_option(mobile="")
        self.accounts.get_contracts_for_customer.return_value = [holder_option(mobile="")]
        self.assertIn("MWK 785,000", self.body(self.post("2*TG-1234")))

    def test_repeated_failed_lookups_are_blocked(self):
        self.accounts.get_account_summary.side_effect = UpyaCustomerNotFound()
        for i in range(3):
            self.assertEqual(self.body(self.post(f"2*TG-000{i}", session_id=f"f{i}")), "END " + MSG_NO_ACCOUNT)
        self.accounts.get_account_summary.side_effect = None
        self.assertEqual(self.body(self.post("2*TG-1234", session_id="f9")), "END " + MSG_TOO_MANY)

    def test_upya_timeout_has_no_local_fallback(self):
        self.accounts.get_account_summary.side_effect = UpyaTimeout()
        self.assertEqual(self.body(self.post("2*TG-1234")), "END " + MSG_UPYA_DOWN)

    # ── pay ──────────────────────────────────────────────────────────────
    def test_pay_is_off_until_configured(self):
        self.assertEqual(self.body(self.post("1")), "END " + MSG_PAY_UNAVAILABLE)
        self.assertFalse(USSDPaymentIntent.objects.exists())

    @patch("payments.ussd.ussd_payments_ready", return_value=True)
    def test_pay_journey_creates_exactly_one_intent_and_never_asks_for_pin(self, _ready):
        responses = [
            self.body(self.post("1")),
            self.body(self.post("1*5,000")),
            self.body(self.post("1*5,000*tg-1234")),
        ]
        self.assertIn("Enter amount (MWK)", responses[0])
        self.assertIn("Enter account number", responses[1])
        confirm = responses[2]
        self.assertTrue(confirm.startswith("CON "))
        self.assertIn("MWK 5,000", confirm)
        self.assertIn("TG-1234", confirm)
        # A third-party payer sees neither the holder's name nor balance.
        self.assertNotIn("Jane", confirm)
        self.assertNotIn("785", confirm)
        done = self.body(self.post("1*5,000*tg-1234*1"))
        self.assertTrue(done.startswith("END "))
        self.assertIn("pending", done)
        self.assertEqual(self.body(self.post("1*5,000*tg-1234*1")), done)
        intent = USSDPaymentIntent.objects.get()
        self.assertEqual(intent.amount, Decimal("5000"))
        self.assertEqual(intent.contract_number, "TG-1234")
        self.assertEqual(intent.phone_number, "265990870616")
        self.assertEqual(intent.status, USSDPaymentIntent.STATUS_PENDING)
        self.assertEqual(intent.idempotency_key, "ussd:sess-1")
        for text in responses:
            self.assertNotIn("PIN", text)
        self.assertFalse(AirtelTransaction.objects.exists(), "initiation happens in the worker, after the session")

    @patch("payments.ussd.ussd_payments_ready", return_value=True)
    def test_pay_confirm_without_the_confirm_step_is_refused(self, _ready):
        self.assertTrue(self.body(self.post("1*5000*TG-1234*1", session_id="jump")).startswith("END "))
        self.assertFalse(USSDPaymentIntent.objects.exists())

    @patch("payments.ussd.ussd_payments_ready", return_value=True)
    def test_pay_invalid_amount_and_cancel(self, _ready):
        self.assertIn("Invalid amount", self.body(self.post("1*abc", session_id="x1")))
        self.assertIn("Invalid amount", self.body(self.post("1*5", session_id="x2")))
        self.post("1", session_id="x3")
        self.post("1*500", session_id="x3")
        self.post("1*500*TG-1234", session_id="x3")
        self.assertIn("Cancelled", self.body(self.post("1*500*TG-1234*2", session_id="x3")))
        self.assertFalse(USSDPaymentIntent.objects.exists())

    @patch("payments.ussd.ussd_payments_ready", return_value=True)
    def test_pay_to_unknown_reference(self, _ready):
        self.accounts.get_account_summary.return_value = None
        self.assertIn("could not use that account", self.body(self.post("1*500*NOPE1", session_id="u")))


@override_settings(**USSD_SETTINGS)
class USSDEventsTests(TestCase):
    def post(self, token=TOKEN, **fields):
        data = {"sessionId": "ev-1", "serviceCode": SERVICE, "phoneNumber": CALLER, "status": "Success",
                "networkCode": "65001", "cost": "MWK 1.5", "durationInMillis": "12345", "hopsCount": "4",
                "input": "1*500*TG-1234*1", "lastAppResponse": "END Thank you", "date": "2026-12-11 10:00:00"}
        data.update(fields)
        url = reverse("ussd_events_callback") + (f"?token={token}" if token else "")
        return self.client.post(url, data=urlencode(data), content_type="application/x-www-form-urlencoded")

    def test_event_stored_once_and_redacted(self):
        self.assertEqual(self.post().status_code, 200)
        self.assertEqual(self.post().status_code, 200)
        event = USSDEvent.objects.get()
        self.assertEqual(event.status, "Success")
        self.assertNotIn("0870616", event.phone_masked)
        self.assertEqual(event.duration_ms, 12345)

    def test_event_needs_token(self):
        self.assertEqual(self.post(token="").status_code, 403)
        self.assertFalse(USSDEvent.objects.exists())

    def test_event_is_not_payment_proof(self):
        intent = USSDPaymentIntent.objects.create(
            phone_number="265990870616", session_id="ev-1", amount=Decimal("500"), contract_number="TG-1234",
            status=USSDPaymentIntent.STATUS_AWAITING_PROVIDER,
        )
        self.post()
        intent.refresh_from_db()
        self.assertEqual(intent.status, USSDPaymentIntent.STATUS_AWAITING_PROVIDER)


class USSDWorkerTests(TestCase):
    def make_intent(self, **kw):
        values = dict(phone_number="265990870616", session_id="w-1", amount=Decimal("500"), contract_number="TG-1234",
                      idempotency_key="ussd:w-1", expires_at=timezone.now() + timedelta(minutes=3))
        values.update(kw)
        return USSDPaymentIntent.objects.create(**values)

    def make_tx(self, status=AirtelTransaction.STATUS_PENDING, **kw):
        return AirtelTransaction.objects.create(
            internal_reference=kw.pop("ref", "TGTEST1"), customer_msisdn="265990870616", amount=Decimal("500"),
            purpose=AirtelTransaction.PURPOSE_UPYA_REPAYMENT, status=status, **kw,
        )

    @patch("payments.ussd_worker.ussd_payments_ready", return_value=True)
    def test_initiation_passes_upya_reference_and_waits_for_airtel(self, _ready):
        intent = self.make_intent()
        service = Mock()
        service.initiate_collection_payment.return_value = self.make_tx()
        from payments.ussd_worker import initiate_pending

        initiate_pending(collection_service=service)
        kwargs = service.initiate_collection_payment.call_args.kwargs
        self.assertEqual(kwargs["payer_reference"], "TG-1234")
        self.assertEqual(kwargs["idempotency_key"], f"ussd-intent:{intent.pk}")
        self.assertEqual(kwargs["purpose"], AirtelTransaction.PURPOSE_UPYA_REPAYMENT)
        intent.refresh_from_db()
        self.assertEqual(intent.status, USSDPaymentIntent.STATUS_AWAITING_PROVIDER)
        # A second pass does not initiate again.
        initiate_pending(collection_service=service)
        self.assertEqual(service.initiate_collection_payment.call_count, 1)

    @patch("payments.ussd_worker.ussd_payments_ready", return_value=True)
    def test_ambiguous_initiation_error_goes_to_review_not_retry(self, _ready):
        intent = self.make_intent()
        service = Mock()
        service.initiate_collection_payment.side_effect = RuntimeError("socket closed")
        from payments.ussd_worker import initiate_pending

        initiate_pending(collection_service=service)
        intent.refresh_from_db()
        self.assertEqual(intent.status, USSDPaymentIntent.STATUS_REVIEW)

    @patch("payments.ussd_worker.ussd_payments_ready", return_value=False)
    def test_switched_off_before_prompt_sends_nothing(self, _ready):
        intent = self.make_intent()
        service = Mock()
        from payments.ussd_worker import initiate_pending

        initiate_pending(collection_service=service)
        intent.refresh_from_db()
        self.assertEqual(intent.status, USSDPaymentIntent.STATUS_FAILED)
        service.initiate_collection_payment.assert_not_called()

    def test_unstarted_intent_expires_without_prompt(self):
        intent = self.make_intent(expires_at=timezone.now() - timedelta(seconds=1))
        from payments.ussd_worker import initiate_pending

        service = Mock()
        initiate_pending(collection_service=service)
        intent.refresh_from_db()
        self.assertEqual(intent.status, USSDPaymentIntent.STATUS_EXPIRED)
        service.initiate_collection_payment.assert_not_called()

    def test_provider_success_then_upya_allocation(self):
        tx = self.make_tx()
        intent = self.make_intent(status=USSDPaymentIntent.STATUS_AWAITING_PROVIDER, airtel_transaction=tx,
                                  initiated_at=timezone.now(), next_check_at=timezone.now())
        enquiry = Mock()

        def enquire(ref):
            AirtelTransaction.objects.filter(internal_reference=ref).update(status=AirtelTransaction.STATUS_SUCCESS, airtel_money_id="MP123")
            return AirtelTransaction.objects.get(internal_reference=ref)

        enquiry.enquire.side_effect = enquire
        gateway = Mock()
        gateway.check_payment_status.return_value = {"_id": "x", "status": "PENDING"}
        from payments.ussd_worker import track_open

        track_open(enquiry_service=enquiry, gateway=gateway)
        intent.refresh_from_db()
        self.assertEqual(intent.status, USSDPaymentIntent.STATUS_PROVIDER_CONFIRMED)
        track_open(enquiry_service=enquiry, gateway=gateway)
        intent.refresh_from_db()
        self.assertEqual(intent.status, USSDPaymentIntent.STATUS_PROVIDER_CONFIRMED, "not allocated until Upya says so")
        gateway.check_payment_status.assert_called_with({"transactionId": "MP123"})
        USSDPaymentIntent.objects.filter(pk=intent.pk).update(next_check_at=timezone.now())
        gateway.check_payment_status.return_value = {"_id": "x", "status": "ACCEPTED"}
        track_open(enquiry_service=enquiry, gateway=gateway)
        intent.refresh_from_db()
        self.assertEqual(intent.status, USSDPaymentIntent.STATUS_ALLOCATED)

    def test_provider_failure_marks_intent_failed(self):
        tx = self.make_tx(status=AirtelTransaction.STATUS_FAILED, failure_reason="Insufficient funds")
        intent = self.make_intent(status=USSDPaymentIntent.STATUS_AWAITING_PROVIDER, airtel_transaction=tx,
                                  initiated_at=timezone.now(), next_check_at=timezone.now())
        from payments.ussd_worker import track_open

        track_open(enquiry_service=Mock(), gateway=Mock())
        intent.refresh_from_db()
        self.assertEqual(intent.status, USSDPaymentIntent.STATUS_FAILED)

    def test_success_without_provider_id_needs_review(self):
        tx = self.make_tx(status=AirtelTransaction.STATUS_SUCCESS)
        intent = self.make_intent(status=USSDPaymentIntent.STATUS_PROVIDER_CONFIRMED, airtel_transaction=tx,
                                  provider_confirmed_at=timezone.now(), next_check_at=timezone.now())
        from payments.ussd_worker import track_open

        gateway = Mock()
        track_open(gateway=gateway)
        intent.refresh_from_db()
        self.assertEqual(intent.status, USSDPaymentIntent.STATUS_REVIEW)
        gateway.check_payment_status.assert_not_called()


class AirtelPayerReferenceTests(TestCase):
    @override_settings(UPYA_AIRTEL_REFERENCE_FIELD="")
    def test_upya_reference_refused_until_field_confirmed(self):
        from payments.airtel_services import AirtelCollectionService

        service = AirtelCollectionService.__new__(AirtelCollectionService)
        service.client = Mock()
        service.client.config.assert_production_allowed = Mock(return_value=None)
        service.client.config.collections_enabled = True
        service.client.config.environment = "production"
        service.client.config.country = "MW"
        service.client.config.currency = "MWK"
        with self.assertRaises(ValueError):
            service.initiate_collection_payment(
                msisdn="0990870616", amount=Decimal("500"), purpose=AirtelTransaction.PURPOSE_UPYA_REPAYMENT,
                payer_reference="TG-1234",
            )
        self.assertFalse(AirtelTransaction.objects.exists())
