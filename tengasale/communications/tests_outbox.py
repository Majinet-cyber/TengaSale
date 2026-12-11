"""SMS outbox, Africa's Talking adapter and delivery reports."""
from datetime import timedelta
from unittest.mock import Mock
from urllib.parse import urlencode

import requests
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from communications.models import SMSDeliveryReport, SMSLog
from communications.outbox import dispatch_due, dispatch_one, queue_sms, record_delivery_report, recover_stale_claims, requeue_for_retry
from communications.providers import (
    OUTCOME_ACCEPTED,
    OUTCOME_CONFIG,
    OUTCOME_FAILED,
    OUTCOME_RETRY,
    OUTCOME_UNKNOWN,
    AfricasTalkingSMSProvider,
    SendResult,
)

PHONE = "+265990870616"
AT_SETTINGS = dict(
    SMS_ENABLED=True, SMS_PROVIDER="africastalking", AFRICASTALKING_USERNAME="sandbox",
    AFRICASTALKING_API_KEY="test-key", AFRICASTALKING_ENVIRONMENT="sandbox",
    AFRICASTALKING_CALLBACK_TOKEN="dlr-token", AFRICASTALKING_CALLBACK_IPS=[],
)


def at_response(status_code=200, payload=None):
    response = Mock()
    response.status_code = status_code
    response.ok = status_code < 400
    response.json.return_value = payload
    response.text = ""
    return response


def accepted_payload(code=101, message_id="ATXid_1"):
    return {"SMSMessageData": {"Message": "Sent to 1/1", "Recipients": [
        {"statusCode": code, "number": PHONE, "status": "Success" if code in (100, 101, 102) else "Failed",
         "cost": "MWK 2.0000", "messageId": message_id}]}}


class FakeProvider:
    name = "africastalking"
    environment = "sandbox"

    def __init__(self, *results):
        self.results = list(results)
        self.calls = 0

    def config_errors(self):
        return []

    def send(self, phone, message):
        self.calls += 1
        return self.results.pop(0)


class AfricasTalkingAdapterTests(TestCase):
    def provider(self, session, **kw):
        values = dict(username="sandbox", api_key="k", environment="sandbox", session=session)
        values.update(kw)
        return AfricasTalkingSMSProvider(**values)

    def test_accepted_is_not_delivered(self):
        session = Mock()
        session.post.return_value = at_response(201, accepted_payload(101))
        result = self.provider(session).send(PHONE, "hi")
        self.assertEqual(result.outcome, OUTCOME_ACCEPTED)
        self.assertEqual(result.provider_message_id, "ATXid_1")
        url = session.post.call_args.args[0]
        self.assertEqual(url, "https://api.sandbox.africastalking.com/version1/messaging")
        self.assertEqual(session.post.call_args.kwargs["headers"]["apiKey"], "k")

    def test_live_uses_live_host(self):
        session = Mock()
        session.post.return_value = at_response(201, accepted_payload())
        self.provider(session, username="majinet", environment="live").send(PHONE, "hi")
        self.assertTrue(session.post.call_args.args[0].startswith("https://api.africastalking.com/"))

    def test_sandbox_and_live_cannot_be_mixed(self):
        self.assertTrue(self.provider(Mock(), username="majinet", environment="sandbox").config_errors())
        self.assertTrue(self.provider(Mock(), username="sandbox", environment="live").config_errors())
        self.assertTrue(self.provider(Mock(), api_key="").config_errors())

    def test_status_codes(self):
        cases = {403: OUTCOME_FAILED, 406: OUTCOME_FAILED, 405: OUTCOME_RETRY, 500: OUTCOME_RETRY, 402: OUTCOME_CONFIG}
        for code, outcome in cases.items():
            session = Mock()
            session.post.return_value = at_response(201, accepted_payload(code))
            self.assertEqual(self.provider(session).send(PHONE, "x").outcome, outcome, code)

    def test_read_timeout_is_unknown_and_connect_timeout_is_retry(self):
        session = Mock()
        session.post.side_effect = requests.ReadTimeout()
        self.assertEqual(self.provider(session).send(PHONE, "x").outcome, OUTCOME_UNKNOWN)
        session.post.side_effect = requests.ConnectTimeout()
        self.assertEqual(self.provider(session).send(PHONE, "x").outcome, OUTCOME_RETRY)

    def test_bad_credentials_is_config(self):
        session = Mock()
        session.post.return_value = at_response(401, None)
        self.assertEqual(self.provider(session).send(PHONE, "x").outcome, OUTCOME_CONFIG)


@override_settings(**AT_SETTINGS)
class OutboxTests(TestCase):
    def queue(self, **kw):
        return queue_sms(PHONE, "Hello", SMSLog.PURPOSE_GENERAL, **kw)

    def test_dedupe_returns_the_first_row(self):
        first = self.queue(dedupe_key="evt:1")
        second = self.queue(dedupe_key="evt:1")
        self.assertEqual(first.pk, second.pk)
        self.assertEqual(SMSLog.objects.count(), 1)

    def test_accepted_records_provider_id_and_is_not_delivered(self):
        sms = self.queue()
        sms = dispatch_one(sms.pk, provider=FakeProvider(SendResult(OUTCOME_ACCEPTED, provider_message_id="ATX1", status_code="101", cost="MWK 2")))
        self.assertEqual(sms.status, SMSLog.STATUS_ACCEPTED)
        self.assertEqual(sms.provider_message_id, "ATX1")
        self.assertIsNone(sms.delivered_at)

    def test_claim_prevents_double_send(self):
        sms = self.queue()
        provider = FakeProvider(SendResult(OUTCOME_ACCEPTED, provider_message_id="A"), SendResult(OUTCOME_ACCEPTED, provider_message_id="B"))
        dispatch_one(sms.pk, provider=provider)
        dispatch_one(sms.pk, provider=provider)
        self.assertEqual(provider.calls, 1)

    def test_unknown_is_never_resent_automatically(self):
        sms = self.queue()
        provider = FakeProvider(SendResult(OUTCOME_UNKNOWN, error="timeout"))
        dispatch_one(sms.pk, provider=provider)
        dispatch_due(provider=provider)
        sms.refresh_from_db()
        self.assertEqual(sms.status, SMSLog.STATUS_UNKNOWN)
        self.assertEqual(provider.calls, 1)

    def test_retry_is_bounded_with_backoff(self):
        sms = self.queue()
        provider = FakeProvider(*[SendResult(OUTCOME_RETRY, error="gateway")] * 3)
        dispatch_one(sms.pk, provider=provider)
        sms.refresh_from_db()
        self.assertEqual(sms.status, SMSLog.STATUS_QUEUED)
        self.assertGreater(sms.next_attempt_at, timezone.now())
        dispatch_due(provider=provider)
        self.assertEqual(provider.calls, 1, "backoff not yet elapsed")
        for _ in range(2):
            SMSLog.objects.filter(pk=sms.pk).update(next_attempt_at=timezone.now() - timedelta(seconds=1))
            dispatch_due(provider=provider)
        sms.refresh_from_db()
        self.assertEqual(sms.status, SMSLog.STATUS_FAILED)
        self.assertEqual(sms.attempts, 3)

    def test_expired_message_is_not_sent(self):
        sms = self.queue(expires_at=timezone.now() - timedelta(seconds=1))
        provider = FakeProvider()
        dispatch_due(provider=provider)
        sms.refresh_from_db()
        self.assertEqual(sms.status, SMSLog.STATUS_EXPIRED)
        self.assertEqual(provider.calls, 0)

    def test_stale_claim_becomes_unknown(self):
        sms = self.queue()
        SMSLog.objects.filter(pk=sms.pk).update(status=SMSLog.STATUS_SENDING, claimed_at=timezone.now() - timedelta(minutes=10))
        recover_stale_claims()
        sms.refresh_from_db()
        self.assertEqual(sms.status, SMSLog.STATUS_UNKNOWN)

    @override_settings(SMS_ENABLED=False)
    def test_disabled_is_pending_config_not_fake_sent(self):
        sms = self.queue()
        self.assertEqual(sms.status, SMSLog.STATUS_PENDING_CONFIG)
        self.assertIsNone(sms.sent_at)

    def test_hq_retry_rules(self):
        sms = self.queue()
        dispatch_one(sms.pk, provider=FakeProvider(SendResult(OUTCOME_FAILED, error="bad number")))
        sms.refresh_from_db()
        requeue_for_retry(sms)
        sms.refresh_from_db()
        self.assertEqual(sms.status, SMSLog.STATUS_QUEUED)
        delivered = self.queue()
        SMSLog.objects.filter(pk=delivered.pk).update(status=SMSLog.STATUS_DELIVERED)
        delivered.refresh_from_db()
        with self.assertRaises(ValueError):
            requeue_for_retry(delivered)
        old = self.queue(expires_at=timezone.now() - timedelta(seconds=1))
        SMSLog.objects.filter(pk=old.pk).update(status=SMSLog.STATUS_FAILED)
        old.refresh_from_db()
        with self.assertRaises(ValueError):
            requeue_for_retry(old)

    def test_inline_dispatch_runs_after_commit(self):
        from unittest.mock import patch

        with patch("communications.outbox.dispatch_one") as dispatch:
            with self.captureOnCommitCallbacks(execute=True):
                sms = queue_sms(PHONE, "OTP 123456", SMSLog.PURPOSE_OTP, dispatch_now=True)
            dispatch.assert_called_once_with(sms.pk)
        self.assertLessEqual(sms.expires_at, timezone.now() + timedelta(minutes=10))


@override_settings(**AT_SETTINGS)
class DeliveryReportTests(TestCase):
    def setUp(self):
        self.sms = queue_sms(PHONE, "Hello", SMSLog.PURPOSE_GENERAL)
        dispatch_one(self.sms.pk, provider=FakeProvider(SendResult(OUTCOME_ACCEPTED, provider_message_id="ATX9")))

    def post(self, token="dlr-token", **data):
        url = reverse("sms_delivery_report_callback") + (f"?token={token}" if token else "")
        return self.client.post(url, data=urlencode(data), content_type="application/x-www-form-urlencoded")

    def test_delivered_then_late_sent_report_does_not_downgrade(self):
        self.assertEqual(self.post(id="ATX9", status="Success", phoneNumber=PHONE, networkCode="65001").status_code, 200)
        self.post(id="ATX9", status="Sent", phoneNumber=PHONE)
        self.sms.refresh_from_db()
        self.assertEqual(self.sms.status, SMSLog.STATUS_DELIVERED)
        self.assertIsNotNone(self.sms.delivered_at)
        self.assertEqual(SMSDeliveryReport.objects.count(), 2)

    def test_duplicate_report_stored_once(self):
        self.post(id="ATX9", status="Failed", failureReason="AbsentSubscriber")
        self.post(id="ATX9", status="Failed", failureReason="AbsentSubscriber")
        self.assertEqual(SMSDeliveryReport.objects.count(), 1)
        self.sms.refresh_from_db()
        self.assertEqual(self.sms.status, SMSLog.STATUS_FAILED)
        self.assertEqual(self.sms.failure_reason, "AbsentSubscriber")

    def test_report_needs_token(self):
        self.assertEqual(self.post(token="", id="ATX9", status="Success").status_code, 403)
        self.assertEqual(SMSDeliveryReport.objects.count(), 0)

    def test_unknown_message_id_is_stored_not_applied(self):
        report, outcome = record_delivery_report({"id": "nope", "status": "Success"})
        self.assertEqual(outcome, "stored")
        self.assertIsNone(report.sms)
