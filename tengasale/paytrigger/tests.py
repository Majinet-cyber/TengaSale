"""PayTrigger: signing, safety switches, idempotent commands, callbacks, repayments and reconciliation.

No test reaches PayTrigger: a fake session stands in for the network.
"""
import json
from datetime import timedelta
from decimal import Decimal

import pytest
import requests
from django.contrib.auth import get_user_model
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from device_lock.models import DeviceLockProfile
from paytrigger import services
from paytrigger.client import CommandsDisabled, PayTriggerClient
from paytrigger.models import PayTriggerCallback, PayTriggerCommand, PayTriggerDevice
from paytrigger.signing import sign, sign_content, verify
from upya_sync.models import UpyaContract

pytestmark = pytest.mark.django_db

KEY = "8qXIGKndpecSDmlLF1HaQ0fN6AREjvs4"  # the document's sample key, not a real one
IMEI = "359581820772412"
ON = dict(PAYTRIGGER_API_KEY=KEY, PAYTRIGGER_ENABLED=True, PAYTRIGGER_LIVE_COMMANDS=False, PAYTRIGGER_TEST_IMEIS="")
LIVE = {**ON, "PAYTRIGGER_LIVE_COMMANDS": True}


class FakeResponse:
    def __init__(self, payload, status=200):
        self.payload, self.status_code = payload, status

    def json(self):
        if isinstance(self.payload, Exception):
            raise self.payload
        return self.payload


class FakeSession:
    """Answers in order; an Exception in the list is raised instead."""

    def __init__(self, *answers):
        self.answers, self.calls = list(answers), []

    def post(self, url, data=None, headers=None, timeout=None):
        self.calls.append({"url": url, "body": json.loads(data), "headers": headers})
        answer = self.answers.pop(0) if self.answers else FakeResponse({"code": 200, "message": "Success"})
        if isinstance(answer, Exception):
            raise answer
        return answer


def ok(data=None):
    return FakeResponse({"code": 200, "message": "Success", "data": data})


def fake(monkeypatch, *answers):
    session = FakeSession(*answers)
    monkeypatch.setattr(services, "client", lambda: PayTriggerClient(session=session, sleep=lambda s: None))
    return session


def upya(**kw):
    number = kw.pop("contract_number", "UP0001")
    values = {"status": "ENABLED", "onboarding_status": "Signed", "review": "real", "serial_number": IMEI,
              "manufacturer": "TECNO", "product_name": "TECNO Spark 30C", "total_cost": Decimal("120000"),
              "total_paid": Decimal("45000"), "recurrent_payment": Decimal("5000"), "currency": "MWK",
              "next_status_update": timezone.now() + timedelta(days=6)}
    values.update(kw)
    return UpyaContract.objects.create(contract_number=number, **values)


# ── signing (document 1.2) ───────────────────────────────────────────────────

def test_signature_matches_the_documents_worked_example():
    body = {"imeiInfo": '[{"expiration":1662136801,"imei":"359581820772412","model":"infinix SMART 6","ram":"2","rom":"32"}]',
            "preLockFlag": False, "apiKey": KEY}
    assert sign(body, KEY) == ("QkI3NkM0ODIzN0NDQzJBM0I2REY1RUY5MjgzRTkxQUNGRTk4M0VFOTY0QzlCMzRG"
                               "NUYzRTE2OTFGMzgzMUFBNw==")


def test_sign_content_drops_nulls_sorts_by_name_and_writes_java_booleans():
    assert sign_content({"b": True, "a": 1, "c": None, "d": "x"}) == "a=1&b=true&d=x"


def test_verify_rejects_a_changed_body_and_a_missing_signature():
    body = {"imei": IMEI, "state": 3000}
    good = sign(body, KEY)
    assert verify(body, good, KEY)
    assert not verify({**body, "state": 5000}, good, KEY)
    assert not verify(body, "", KEY) and not verify(body, good, "")


# ── client safety switches and retries ───────────────────────────────────────

@override_settings(PAYTRIGGER_API_KEY=KEY, PAYTRIGGER_ENABLED=False)
def test_nothing_is_called_while_switched_off():
    session = FakeSession()
    assert not PayTriggerClient(session=session).license().ok
    assert session.calls == []


@override_settings(**ON)
def test_commands_are_refused_while_live_commands_are_off():
    session = FakeSession()
    with pytest.raises(CommandsDisabled):
        PayTriggerClient(session=session).remove_lock(imei=IMEI)
    assert session.calls == []


@override_settings(**{**ON, "PAYTRIGGER_TEST_IMEIS": IMEI})
def test_a_listed_test_phone_may_receive_commands():
    session = FakeSession(ok())
    assert PayTriggerClient(session=session).remove_lock(imei=IMEI).ok
    with pytest.raises(CommandsDisabled):
        PayTriggerClient(session=session).remove_lock(imei="111111111111111")


@override_settings(**LIVE)
def test_request_uses_documented_address_and_a_valid_signature():
    session = FakeSession(ok())
    PayTriggerClient(session=session).enroll([{"imei": IMEI, "expiration": 1900000000, "orderNum": "UP0001"}])
    call = session.calls[0]
    assert call["url"] == "https://paytrigger.transsion-os.com/PayTrigger/api/partner/lock/v1/imei/input"
    assert isinstance(call["body"]["imeiInfo"], str)  # 3.1: the list goes as a JSON string
    assert call["body"]["preLockFlag"] is False
    assert verify(call["body"], call["headers"]["sign"], KEY)


@override_settings(**LIVE)
def test_repayment_update_carries_the_key_in_related_merchant():
    session = FakeSession(ok())
    PayTriggerClient(session=session).update_repayment(next_repay_time=1900000000, imei=IMEI, repayed_amt=45000)
    body = session.calls[0]["body"]
    assert body["relatedMerchant"] == KEY and "apiKey" not in body
    assert session.calls[0]["url"].endswith("/api/partner/lock/v1/updateRepayInfo")


@override_settings(**ON)
def test_reads_retry_on_server_errors_but_not_on_the_rate_limit():
    session = FakeSession(FakeResponse({"code": 500, "message": "Server Error"}), ok({"remainingAmountOfLicense": 5}))
    result = PayTriggerClient(session=session, sleep=lambda s: None).license()
    assert result.ok and result.attempts == 2
    limited = FakeSession(FakeResponse({"code": 510, "message": "Frequent requests"}))
    result = PayTriggerClient(session=limited, sleep=lambda s: None).license()
    assert not result.ok and len(limited.calls) == 1 and "daily limit" in result.plain_error


@override_settings(**LIVE)
def test_a_command_is_never_resent_after_the_network_failed_mid_call():
    session = FakeSession(requests.exceptions.ReadTimeout())
    result = PayTriggerClient(session=session, sleep=lambda s: None).remove_lock(imei=IMEI)
    assert not result.ok and len(session.calls) == 1


@override_settings(**LIVE)
def test_a_command_is_retried_only_when_the_connection_was_never_made():
    session = FakeSession(requests.exceptions.ConnectTimeout(), ok())
    assert PayTriggerClient(session=session, sleep=lambda s: None).remove_lock(imei=IMEI).ok
    assert len(session.calls) == 2


@override_settings(**ON)
def test_batch_status_refuses_more_than_100_phones():
    with pytest.raises(ValueError):
        PayTriggerClient(session=FakeSession()).batch_lock_state([str(i) for i in range(101)])


# ── idempotent commands and repayments ───────────────────────────────────────

@override_settings(**ON)
def test_commands_are_held_and_listed_while_live_is_off(monkeypatch):
    session = fake(monkeypatch)
    cmd = services.sync_repayment(upya())
    assert cmd.status == PayTriggerCommand.ST_HELD and session.calls == []
    assert "apiKey" not in json.dumps(cmd.request_body) and KEY not in json.dumps(cmd.request_body)


@override_settings(**LIVE)
def test_the_same_repayment_is_sent_once(monkeypatch):
    session = fake(monkeypatch, ok())
    contract = upya()
    first = services.sync_repayment(contract)
    again = services.sync_repayment(contract)
    assert first.pk == again.pk and first.status == PayTriggerCommand.ST_SENT and len(session.calls) == 1
    body = session.calls[0]["body"]
    assert body["repayedAmt"] == 45000 and body["totalAmt"] == 120000 and body["nextRepayAmt"] == 5000
    assert body["nextRepayTime"] == int(contract.next_status_update.timestamp())
    assert body["orderNum"] == "UP0001" and body["currencyType"] == "MWK"


@override_settings(**LIVE)
def test_a_new_payment_sends_a_new_update(monkeypatch):
    session = fake(monkeypatch, ok(), ok())
    contract = upya()
    services.sync_repayment(contract)
    contract.total_paid = Decimal("50000")
    contract.next_status_update += timedelta(days=7)
    services.sync_repayment(contract)
    assert PayTriggerCommand.objects.filter(endpoint="update_repay").count() == 2 and len(session.calls) == 2


@override_settings(**LIVE)
def test_a_customer_behind_on_payments_gets_no_update(monkeypatch):
    session = fake(monkeypatch)
    assert services.sync_repayment(upya(next_status_update=timezone.now() - timedelta(days=1))) is None
    assert session.calls == []


@override_settings(**LIVE)
def test_unknown_outcome_is_not_resent_and_refusal_waits_an_hour(monkeypatch):
    session = fake(monkeypatch, requests.exceptions.ReadTimeout())
    contract = upya()
    assert services.sync_repayment(contract).status == PayTriggerCommand.ST_UNKNOWN
    assert services.sync_repayment(contract).status == PayTriggerCommand.ST_UNKNOWN and len(session.calls) == 1

    session = fake(monkeypatch, FakeResponse({"code": 20001, "message": "DeviceTag or imei does not exist"}))
    cmd = services.remove_after_payoff(upya(contract_number="UP0002", serial_number="359581820772413", status="PAIDOFF"))
    assert cmd.status == PayTriggerCommand.ST_FAILED and "does not know this device" in cmd.response_message
    services.remove_after_payoff(UpyaContract.objects.get(contract_number="UP0002"))
    assert len(session.calls) == 1


@override_settings(**ON, PAYTRIGGER_REPAYMENT_SYNC=True)
def test_sync_covers_only_transsion_phones(monkeypatch):
    fake(monkeypatch)
    upya()
    upya(contract_number="UP0003", serial_number="350000000000003", manufacturer="Samsung", product_name="Galaxy A17")
    assert services.sync_repayments()["contracts"] == 1


@override_settings(**ON)
def test_sync_is_off_unless_switched_on(monkeypatch):
    session = fake(monkeypatch)
    upya()
    assert services.sync_repayments()["contracts"] == 0 and session.calls == []


# ── callbacks (3.5) ──────────────────────────────────────────────────────────

CALLBACK = {"productModel": "TECNO", "deviceTag": "IST3PDUZ", "expiration": 1900000000, "state": 3000,
            "mobileStatus": 2000, "serverState": 3000, "orderNum": "UP0001", "activeTime": 1890000000,
            "clientRemoveTime": None, "serverRemoveTime": None, "imei": IMEI, "notifyType": 1000}


def post_callback(client, body, signature=None):
    return client.post(reverse("webhook_paytrigger"), data=json.dumps(body), content_type="application/json",
                       headers={"sign": signature if signature is not None else sign(body, KEY)})


@override_settings(**ON)
def test_signed_callback_updates_the_phone_once_and_answers_200(client):
    profile = DeviceLockProfile.objects.create(imei=IMEI, lock_provider="paytrigger", lock_status="enrolled")
    res = post_callback(client, CALLBACK)
    assert res.status_code == 200 and res.json()["code"] == 200
    device = PayTriggerDevice.objects.get(imei=IMEI)
    assert device.device_tag == "IST3PDUZ" and device.server_state == 3000 and device.mobile_locked is False
    profile.refresh_from_db()
    assert profile.lock_status == "unlocked" and profile.provider_device_id == "IST3PDUZ"
    assert post_callback(client, CALLBACK).status_code == 200  # PayTrigger repeats until it hears 200
    cb = PayTriggerCallback.objects.get()
    assert cb.times_received == 2 and profile.events.count() == 1


@override_settings(**ON)
def test_unsigned_callback_changes_nothing(client):
    profile = DeviceLockProfile.objects.create(imei=IMEI, lock_provider="paytrigger", lock_status="enrolled")
    res = post_callback(client, {**CALLBACK, "mobileStatus": 1000}, signature="forged")
    assert res.status_code == 401 and res.json()["code"] == 40000
    profile.refresh_from_db()
    assert profile.lock_status == "enrolled" and not PayTriggerDevice.objects.exists()
    assert PayTriggerCallback.objects.get().verified is False


@override_settings(**ON)
def test_locked_and_removed_callbacks_map_to_tenga_states(client):
    profile = DeviceLockProfile.objects.create(imei=IMEI, lock_provider="paytrigger", lock_status="active")
    post_callback(client, {**CALLBACK, "mobileStatus": 1000})
    profile.refresh_from_db()
    assert profile.lock_status == "locked"
    post_callback(client, {**CALLBACK, "notifyType": 2000, "state": 5000, "serverState": 5000,
                           "serverRemoveTime": 1895000000})
    profile.refresh_from_db()
    assert profile.lock_status == "released" and profile.is_released


@override_settings(**ON)
def test_strong_lock_limit_notice_is_recorded_without_changing_the_phone(client):
    body = {"notifyType": 4000, "deviceTag": "3WGHPKCJ", "orderNum": "LOAN1", "imei": "", "tip": "limit"}
    assert post_callback(client, body).status_code == 200
    assert "strong-lock" in PayTriggerCallback.objects.get().outcome and not PayTriggerDevice.objects.exists()


@override_settings(**ON)
def test_portal_test_call_passes_but_changes_nothing(client):
    res = client.post(reverse("webhook_paytrigger"), data='{"msg":"hello"}', content_type="application/json")
    assert res.status_code == 200 and res.json()["code"] == 200
    assert not PayTriggerDevice.objects.exists() and PayTriggerCallback.objects.get().verified is False


@override_settings(**ON)
def test_bad_json_is_refused(client):
    res = client.post(reverse("webhook_paytrigger"), data="not json", content_type="application/json")
    assert res.status_code == 400


# ── provider and reconciliation ──────────────────────────────────────────────

@override_settings(**ON, DEVICE_LOCK_ENABLED=True)
def test_provider_never_pretends_to_lock_and_keeps_state_when_held(monkeypatch):
    from services.device_lock.registry import clear_provider_cache
    from services.device_lock.service import lock_device, unlock_device

    clear_provider_cache()
    fake(monkeypatch)
    upya()
    profile = DeviceLockProfile.objects.create(imei=IMEI, lock_provider="paytrigger", lock_status="locked")
    assert lock_device(profile)["success"] is False
    result = unlock_device(profile)
    profile.refresh_from_db()
    assert result["held"] and profile.lock_status == "locked"
    clear_provider_cache()


@override_settings(**ON)
def test_reconciliation_lists_differences_and_sends_no_commands(monkeypatch):
    now = timezone.now()
    upya()  # paid up, but PayTrigger has it locked and with another date
    upya(contract_number="UP0004", serial_number="359581820772414", status="PAIDOFF")  # still active in PayTrigger
    upya(contract_number="UP0005", serial_number="359581820772415")  # missing from PayTrigger
    rows = [
        {"imei": IMEI, "deviceTag": "AAA", "serverState": 3000, "lockState": 3000, "mobileStatus": 1000,
         "expiration": int((now - timedelta(days=3)).timestamp()), "orderNum": "UP0001"},
        {"imei": "359581820772414", "deviceTag": "BBB", "serverState": 3000, "mobileStatus": 2000,
         "expiration": int((now + timedelta(days=6)).timestamp())},
    ]
    session = fake(monkeypatch, ok(rows))
    run = services.reconcile()
    kinds = sorted(run.issues.values_list("kind", flat=True))
    assert kinds == ["expiration_mismatch", "locked_but_paid", "not_in_paytrigger", "not_removed_after_payoff"]
    assert run.calls_used == 1 and len(session.calls) == 1
    assert session.calls[0]["url"].endswith("/batchFindLockState")
    assert not PayTriggerCommand.objects.exists()


@override_settings(**ON)
def test_reconciliation_stops_on_an_error_instead_of_reporting_every_phone_missing(monkeypatch):
    upya()
    fake(monkeypatch, FakeResponse({"code": 40001, "message": "Request ip is not in whitelist"}))
    run = services.reconcile()
    assert "whitelist" in run.error and run.issues_found == 0


# ── HQ page ──────────────────────────────────────────────────────────────────

@pytest.fixture
def hq(client):
    client.force_login(get_user_model().objects.create_superuser("pt-admin", "p@example.invalid", "test-pass-123"))
    session = client.session
    session["tenga_mfa_ok"] = True
    session.save()
    return client


@override_settings(**ON)
def test_hq_page_says_reading_only_never_live_while_commands_are_off(hq, monkeypatch):
    fake(monkeypatch, ok([]))
    upya()
    services.reconcile()
    page = hq.get(reverse("hq_paytrigger")).content.decode()
    assert "Reading only" in page and "Tenga sends nothing that changes a phone" in page
    assert KEY not in page
