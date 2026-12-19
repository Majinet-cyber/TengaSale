"""
PayTrigger Partner API client. Every address and field here is from the Partner API document of
18 May 2026 (section 3). Nothing undocumented is sent.

Two kinds of call:
* Reads (status, licence, model, settings, feedback, promise-to-pay). Allowed when
  PAYTRIGGER_ENABLED is on and a key is set. Retried on network and server errors, never on 510
  (PayTrigger's rate limit: retrying only uses up the daily allowance).
* Commands (enrol, cancel, repayment update, remove, temporary unlock, rules, push, PIN, find
  phone, SIM reset, company settings). These change a customer's phone. They are refused unless
  PAYTRIGGER_LIVE_COMMANDS is on, or every IMEI involved is listed in PAYTRIGGER_TEST_IMEIS.
  They are retried only when the connection was never made, so a command is never sent twice.

The API key lives only in the server environment. It is never logged or stored: payloads are
redacted before they reach the database.
"""

import json
import logging
import time
from dataclasses import dataclass, field

import requests
from django.conf import settings

from .signing import sign

logger = logging.getLogger("tengasale.paytrigger")

DEFAULT_BASE_URL = "https://paytrigger.transsion-os.com/PayTrigger"  # 1.1 A, markets outside India

READ = "read"
COMMAND = "command"

# name: (path, kind)
ENDPOINTS = {
    "enroll": ("/api/partner/lock/v1/imei/input", COMMAND),                 # 3.1
    "unenroll": ("/api/partner/lock/v1/imei/cancel", COMMAND),              # 3.2
    "update_repay": ("/api/partner/lock/v1/updateRepayInfo", COMMAND),      # 3.3
    "remove_lock": ("/api/partner/lock/v1/removeLock", COMMAND),            # 3.4
    "push": ("/api/partner/push/v1/sendPushInfo", COMMAND),                 # 3.6
    "batch_push": ("/api/partner/push/v1/sendBatchPushInfo", COMMAND),      # 3.7
    "company_config": ("/api/partner/company/v1/queryCompanyConfigInfo", READ),  # 3.8
    "temp_unlock": ("/api/partner/unlock/v1/tempUnlock", COMMAND),          # 3.9
    "set_lock_rule": ("/api/partner/lockRule/v1/setLockRule", COMMAND),     # 3.10
    "lock_state": ("/api/partner/lock/v1/findLockState", READ),             # 3.11
    "batch_lock_state": ("/api/partner/lock/v1/batchFindLockState", READ),  # 3.12
    "get_device": ("/api/partner/lock/v1/getDevice", READ),                 # 3.13
    "offline_pin": ("/api/partner/unlock/v1/verifyCode", COMMAND),          # 3.14
    "license": ("/api/partner/company/v1/checkLicense", READ),              # 3.15
    "device_model": ("/api/partner/model/v1/get", READ),                    # 3.16
    "update_company_rule": ("/api/partner/company/v1/lock-rule/update", COMMAND),  # 3.17
    "update_customize": ("/api/partner/company/v1/customize/update", COMMAND),     # 3.18
    "feedback": ("/api/partner/feedback/v1/query", READ),                   # 3.19
    "find_phone_submit": ("/api/partner/anti-theft/v1/submit", COMMAND),    # 3.20
    "find_phone_close": ("/api/partner/anti-theft/v1/close", COMMAND),      # 3.21
    "find_phone_status": ("/api/partner/anti-theft/v1/status", READ),       # 3.22
    "batch_update_repay": ("/api/partner/lock/v1/batchUpdateRepayInfo", COMMAND),  # 3.23
    "batch_remove": ("/api/partner/lock/v1/batchRemoveLock", COMMAND),      # 3.24
    "promise_pay": ("/api/partner/promise-pay/v1/list", READ),              # 3.25
    "sim_reset": ("/api/partner/sim-lock/v1/reset", COMMAND),               # 3.26
}

RATE_LIMITED = 510
RETRYABLE_CODES = {500, 9900, 9999}
SECRET_FIELDS = ("apiKey", "relatedMerchant")

# Error codes from section 4 that need a person, in plain words.
PLAIN_ERRORS = {
    510: "PayTrigger's daily limit for this call was reached. Try again tomorrow.",
    530: "PayTrigger rejected Tenga's signature.",
    20001: "PayTrigger does not know this device, or its tag and IMEI do not match.",
    20003: "PayTrigger does not accept the API key, or it has expired.",
    20004: "PayTrigger refused this change for the phone's current state.",
    20005: "The API key has no permission for this action.",
    30011: "No PayTrigger licences left.",
    30021: "Another company has already registered this phone in PayTrigger.",
    40000: "PayTrigger rejected Tenga's signature.",
    40001: "Tenga's server address is not on PayTrigger's IP whitelist.",
    40003: "PayTrigger needs Tenga's server address on its IP whitelist.",
    50008: "This phone has had too many calls today. Try again after 24 hours.",
    50010: "The phone is not overdue, so it cannot be temporarily unlocked.",
    50014: "The phone's anti-theft lock is on, so it cannot be temporarily unlocked.",
    50015: "This IMEI is already enrolled or active in PayTrigger.",
    50021: "Some IMEIs could not be enrolled.",
    50022: "An expiration date is needed for this enrolment.",
}


class CommandsDisabled(Exception):
    """A command that would change a phone was refused by Tenga's own safety switch."""


@dataclass
class PayTriggerResponse:
    ok: bool
    endpoint: str
    http_status: int | None = None
    code: int | None = None
    message: str = ""
    data: object = None
    error: str = ""
    attempts: int = 1
    raw: dict = field(default_factory=dict)

    @property
    def plain_error(self) -> str:
        if self.ok:
            return ""
        return PLAIN_ERRORS.get(self.code, self.error or self.message or "PayTrigger did not answer.")


def api_key() -> str:
    return getattr(settings, "PAYTRIGGER_API_KEY", "") or ""


def base_url() -> str:
    return (getattr(settings, "PAYTRIGGER_BASE_URL", "") or DEFAULT_BASE_URL).rstrip("/")


def reads_enabled() -> bool:
    return bool(getattr(settings, "PAYTRIGGER_ENABLED", False) and api_key())


def live_commands() -> bool:
    return bool(reads_enabled() and getattr(settings, "PAYTRIGGER_LIVE_COMMANDS", False))


def test_imeis() -> set[str]:
    raw = getattr(settings, "PAYTRIGGER_TEST_IMEIS", "") or ""
    return {part.strip() for part in raw.split(",") if part.strip()}


def command_allowed(imeis) -> bool:
    """Commands are allowed when live, or when every IMEI they touch is a listed test phone."""
    if not reads_enabled():
        return False
    if live_commands():
        return True
    imeis = [i for i in (imeis or []) if i]
    allowed = test_imeis()
    return bool(imeis) and all(i in allowed for i in imeis)


def redact(body) -> dict:
    if not isinstance(body, dict):
        return {}
    return {k: ("[hidden]" if k in SECRET_FIELDS else v) for k, v in body.items()}


class PayTriggerClient:
    def __init__(self, session=None, sleep=time.sleep):
        self.session = session or requests.Session()
        self.sleep = sleep
        self.timeout = int(getattr(settings, "PAYTRIGGER_TIMEOUT_SECONDS", 20) or 20)

    # ── transport ──────────────────────────────────────────────────────────────
    def call(self, name: str, body: dict, imeis=None) -> PayTriggerResponse:
        path, kind = ENDPOINTS[name]
        if not reads_enabled():
            return PayTriggerResponse(ok=False, endpoint=name, error="PayTrigger is switched off in Tenga.")
        if kind == COMMAND and not command_allowed(imeis):
            raise CommandsDisabled(
                f"PayTrigger command '{name}' refused: live commands are off and not every phone is a test phone.")

        body = {k: v for k, v in body.items() if v is not None}
        headers = {"Content-Type": "application/json; charset=UTF-8", "sign": sign(body, api_key())}
        data = json.dumps(body, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        attempts = 3 if kind == READ else 2
        last = PayTriggerResponse(ok=False, endpoint=name, error="Not sent.")
        for attempt in range(1, attempts + 1):
            try:
                resp = self.session.post(base_url() + path, data=data, headers=headers, timeout=self.timeout)
            except requests.exceptions.ConnectTimeout:
                # The connection was never made, so nothing reached PayTrigger: safe to retry.
                last = PayTriggerResponse(ok=False, endpoint=name, error="Could not connect to PayTrigger.", attempts=attempt)
            except requests.exceptions.RequestException as exc:
                last = PayTriggerResponse(ok=False, endpoint=name, error=f"Network error: {type(exc).__name__}", attempts=attempt)
                if kind == COMMAND:
                    # It may have arrived. Never resend a command blindly.
                    return last
            else:
                last = self._parse(name, resp, attempt)
                if last.ok or kind == COMMAND or not self._retryable(last):
                    return last
            if attempt < attempts:
                self.sleep(attempt)
        return last

    @staticmethod
    def _retryable(r: PayTriggerResponse) -> bool:
        if r.code == RATE_LIMITED:
            return False
        return (r.http_status or 0) >= 500 or r.code in RETRYABLE_CODES

    @staticmethod
    def _parse(name, resp, attempt) -> PayTriggerResponse:
        try:
            payload = resp.json()
        except ValueError:
            return PayTriggerResponse(ok=False, endpoint=name, http_status=resp.status_code,
                                      error=f"PayTrigger answered HTTP {resp.status_code} without JSON.", attempts=attempt)
        if not isinstance(payload, dict):
            payload = {"data": payload}
        code = payload.get("code")
        try:
            code = int(code) if code is not None else None
        except (TypeError, ValueError):
            code = None
        ok = resp.status_code == 200 and code == 200
        return PayTriggerResponse(ok=ok, endpoint=name, http_status=resp.status_code, code=code,
                                  message=str(payload.get("message") or ""), data=payload.get("data"),
                                  error="" if ok else str(payload.get("message") or f"HTTP {resp.status_code}"),
                                  attempts=attempt, raw=payload)

    # ── documented calls ──────────────────────────────────────────────────────
    def _key(self):
        return {"apiKey": api_key()}

    def enroll(self, devices: list[dict], lock_immediately=False):
        """3.1. devices: dicts of the documented imeiInfo fields (imei, expiration, orderNum, model, ...)."""
        info = json.dumps([{k: v for k, v in d.items() if v is not None} for d in devices],
                          separators=(",", ":"), ensure_ascii=False)
        return self.call("enroll", {**self._key(), "imeiInfo": info, "preLockFlag": bool(lock_immediately)},
                         imeis=[d.get("imei") for d in devices])

    def unenroll(self, imeis: list[str]):
        return self.call("unenroll", {**self._key(), "imeiInfo": ",".join(imeis)}, imeis=imeis)

    def update_repayment(self, *, next_repay_time: int, imei=None, device_tag=None, repayed_amt=None,
                         total_amt=None, next_repay_amt=None, currency=None, current_term=None, total_term=None,
                         order_num=None, phone=None, description=None, rule_num=None):
        """3.3. relatedMerchant carries the API key; there is no apiKey field on this call."""
        body = {"relatedMerchant": api_key(), "nextRepayTime": int(next_repay_time), "imei": imei,
                "deviceTag": device_tag, "repayedAmt": repayed_amt, "totalAmt": total_amt,
                "nextRepayAmt": next_repay_amt, "currencyType": currency, "currentTerm": current_term,
                "totalTerm": total_term, "orderNum": order_num, "phoneNum": phone, "description": description,
                "ruleNum": rule_num}
        return self.call("update_repay", body, imeis=[imei])

    def remove_lock(self, imei=None, device_tag=None):
        return self.call("remove_lock", {**self._key(), "imei": imei, "deviceTag": device_tag}, imeis=[imei])

    def temp_unlock(self, imei=None, device_tag=None, duration=None, unit=None):
        """3.9. unit is HOURS (1-720) or MINUTES (1-1440)."""
        return self.call("temp_unlock", {**self._key(), "imei": imei, "deviceTag": device_tag,
                                         "tempLockTime": duration, "timeUnit": unit}, imeis=[imei])

    def lock_state(self, imei=None, device_tag=None, order_num=None):
        return self.call("lock_state", {**self._key(), "imei": imei, "deviceTag": device_tag, "orderNum": order_num})

    def batch_lock_state(self, imeis: list[str]):
        """3.12. Up to 100 IMEIs per call, and 100 calls a day."""
        if len(imeis) > 100:
            raise ValueError("PayTrigger accepts at most 100 IMEIs per status query.")
        return self.call("batch_lock_state", {**self._key(), "imei": ",".join(imeis)})

    def get_device(self, imei):
        return self.call("get_device", {**self._key(), "imei": imei})

    def license(self):
        return self.call("license", self._key())

    def company_config(self):
        return self.call("company_config", self._key())

    def device_model(self, imei):
        return self.call("device_model", {**self._key(), "imei": imei})

    def offline_pin(self, captcha, imei=None, device_tag=None):
        return self.call("offline_pin", {**self._key(), "imei": imei, "deviceTag": device_tag, "captcha": captcha},
                         imeis=[imei])

    def push(self, *, title, content, push_type, imei=None, device_tag=None, h5link=None, deeplink=None,
             deeplink_pkg=None, img_url=None):
        return self.call("push", {**self._key(), "imei": imei, "deviceTag": device_tag, "title": title,
                                  "content": content, "pushType": push_type, "h5link": h5link,
                                  "deeplink": deeplink, "deeplinkPkg": deeplink_pkg, "imgUrl": img_url},
                         imeis=[imei])

    def feedback(self, start: str, end: str, page=1, size=100, imei=None, device_tag=None, feedback_type=None):
        return self.call("feedback", {**self._key(), "startTime": start, "endTime": end, "pageNum": page,
                                      "pageSize": size, "imei": imei, "deviceTag": device_tag,
                                      "feedbackType": feedback_type})

    def promise_pay(self, page=1, size=100, imei=None, device_tag=None):
        return self.call("promise_pay", {**self._key(), "pageNum": page, "pageSize": size, "imei": imei,
                                         "deviceTag": device_tag})

    def find_phone_status(self, imei=None, device_tag=None):
        return self.call("find_phone_status", {**self._key(), "imei": imei, "deviceTag": device_tag})
