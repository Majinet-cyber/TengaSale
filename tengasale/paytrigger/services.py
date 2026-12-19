"""
PayTrigger workflows: enrolment at handover, repayment updates from Upya, removal after payoff,
status reads and reconciliation.

How PayTrigger locks (document sections 2, 3.1, 3.3): a phone carries an expiration time. When it
passes, the phone locks by the company's lock rules. Each repayment update moves the expiration
forward and unlocks. There is no "lock now" call, so Tenga never invents one: it keeps PayTrigger's
expiration equal to Upya's own access end (nextStatusUpdate).

Upya is the record for contracts and money. Tenga only passes Upya's figures on; it never makes
its own.
"""

import hashlib
import logging
from datetime import datetime, timedelta, timezone as dt_timezone
from decimal import Decimal

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from .client import CommandsDisabled, PayTriggerClient, command_allowed, reads_enabled, redact
from .models import (PayTriggerCallback, PayTriggerCommand, PayTriggerDevice, PayTriggerReconciliationIssue,
                     PayTriggerReconciliationRun)

logger = logging.getLogger("tengasale.paytrigger")

TRANSSION_BRANDS = ("tecno", "infinix", "itel")
MAX_BATCH = 100
EXPIRATION_TOLERANCE = timedelta(hours=24)
RETRY_FAILED_AFTER = timedelta(hours=1)


# ── small helpers ────────────────────────────────────────────────────────────

def to_ts(value) -> int | None:
    return int(value.timestamp()) if value else None


def from_ts(value):
    """PayTrigger uses seconds, except a few millisecond fields (3.25). Accept both."""
    if value in (None, "", 0):
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    if number > 10**11:
        number //= 1000
    return datetime.fromtimestamp(number, tz=dt_timezone.utc)


def money(value):
    """Amounts go as JSON numbers with at most two decimals (3.3). Whole amounts stay whole."""
    if value is None:
        return None
    value = Decimal(value).quantize(Decimal("0.01"))
    return int(value) if value == value.to_integral_value() else float(value)


def is_transsion(*texts) -> bool:
    joined = " ".join(t for t in texts if t).lower()
    return any(brand in joined for brand in TRANSSION_BRANDS)


def currency() -> str:
    return (getattr(settings, "PAYTRIGGER_CURRENCY", "") or "MWK")[:4]


def client() -> PayTriggerClient:
    return PayTriggerClient()


# ── device state ─────────────────────────────────────────────────────────────

def lock_status_for(server_state, mobile_locked, removed=False) -> str:
    from device_lock.models import DeviceLockProfile as P

    if removed or server_state == 5000:
        return P.STATUS_RELEASED
    if mobile_locked is True:
        return P.STATUS_LOCKED
    if server_state == 3000:
        return P.STATUS_ACTIVE if mobile_locked is None else P.STATUS_UNLOCKED
    if server_state in (500, 1000, 2000):
        return P.STATUS_ENROLLED
    return P.STATUS_UNKNOWN


def _int_or_none(value):
    try:
        return int(value) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None


def record_device_state(data: dict, source: str) -> PayTriggerDevice | None:
    """Save what PayTrigger said about one phone and bring its Tenga lock profile in line."""
    imei = str(data.get("imei") or "").strip()
    tag = str(data.get("deviceTag") or "").strip()
    if not imei and tag:
        found = PayTriggerDevice.objects.filter(device_tag=tag).first()
        imei = found.imei if found else ""
    if not imei:
        return None
    mobile = _int_or_none(data.get("mobileStatus"))
    server_lock = _int_or_none(data.get("serverLockStatus"))
    fields = {
        "lock_state": _int_or_none(data.get("lockState", data.get("state"))),
        "server_state": _int_or_none(data.get("serverState")),
        "mobile_locked": {1000: True, 2000: False}.get(mobile),
        "server_locked": {1000: True, 2000: False}.get(server_lock),
        "expiration": from_ts(data.get("expiration")),
        "active_time": from_ts(data.get("activeTime")),
        "last_connect_time": from_ts(data.get("lastConnectTime")),
        "removed_at": from_ts(data.get("clientRemoveTime")) or from_ts(data.get("serverRemoveTime")),
        "lock_rule_num": _int_or_none(data.get("lockRuleNum")),
        "raw": {k: v for k, v in data.items() if k not in ("apiKey", "relatedMerchant")},
        "source": source,
    }
    if tag:
        fields["device_tag"] = tag
    if data.get("orderNum"):
        fields["order_num"] = str(data["orderNum"])[:60]
    if data.get("model") or data.get("productModel"):
        fields["model"] = str(data.get("model") or data.get("productModel"))[:80]
    # A callback reports only what changed: keep what we knew for fields it leaves out.
    if source == "callback":
        fields = {k: v for k, v in fields.items() if v is not None or k == "raw"}
    device, _ = PayTriggerDevice.objects.update_or_create(imei=imei, defaults=fields)
    _update_profiles(device)
    return device


def _update_profiles(device: PayTriggerDevice) -> None:
    from device_lock.models import DeviceLockEvent, DeviceLockProfile

    status = lock_status_for(device.server_state, device.mobile_locked, removed=bool(device.removed_at)
                             and device.server_state == 5000)
    for profile in DeviceLockProfile.objects.filter(imei=device.imei, lock_provider=DeviceLockProfile.PROVIDER_PAYTRIGGER):
        before = profile.lock_status
        changed = []
        if status != DeviceLockProfile.STATUS_UNKNOWN and profile.lock_status != status:
            profile.lock_status = status
            changed.append("lock_status")
        if device.device_tag and profile.provider_device_id != device.device_tag:
            profile.provider_device_id = device.device_tag
            changed.append("provider_device_id")
        if status == DeviceLockProfile.STATUS_RELEASED and not profile.is_released:
            profile.is_released = True
            changed.append("is_released")
        profile.last_sync_at = timezone.now()
        profile.save(update_fields=changed + ["last_sync_at", "updated_at"])
        if "lock_status" in changed:
            DeviceLockEvent.objects.create(
                lock_profile=profile, event_type=DeviceLockEvent.TYPE_STATUS_SYNC, status_before=before,
                status_after=profile.lock_status, trigger_source=DeviceLockEvent.SOURCE_WEBHOOK
                if device.source == "callback" else DeviceLockEvent.SOURCE_SYSTEM,
                response_payload={"provider": "paytrigger", "server_state": device.server_state,
                                  "mobile_locked": device.mobile_locked}, notes=f"PayTrigger {device.source}")


# ── commands (idempotent, audited) ───────────────────────────────────────────

def send_command(key: str, endpoint: str, call, *, imei="", contract_number="", body=None, reason=""):
    """
    Send one command once. `call` is a no-argument function that makes the client call.

    A key already sent, or left unknown after a network failure, is never sent again here.
    A command refused by the safety switch is kept as held, and tried again next time.
    """
    with transaction.atomic():
        cmd, created = PayTriggerCommand.objects.select_for_update().get_or_create(
            key=key, defaults={"endpoint": endpoint, "imei": imei or "", "contract_number": contract_number or "",
                               "request_body": redact(body or {}), "reason": reason[:255]})
        if not created and cmd.status in (PayTriggerCommand.ST_SENT, PayTriggerCommand.ST_UNKNOWN):
            return cmd
        if (not created and cmd.status == PayTriggerCommand.ST_FAILED
                and cmd.updated_at > timezone.now() - RETRY_FAILED_AFTER):
            return cmd  # refused recently: wait before asking again
        if not command_allowed([imei]):
            if cmd.status != PayTriggerCommand.ST_HELD:
                cmd.status = PayTriggerCommand.ST_HELD
                cmd.save(update_fields=["status", "updated_at"])
            return cmd
        cmd.attempts += 1
        cmd.status = PayTriggerCommand.ST_PENDING
        cmd.save(update_fields=["attempts", "status", "updated_at"])

    try:
        result = call()
    except CommandsDisabled:
        cmd.status = PayTriggerCommand.ST_HELD
        cmd.save(update_fields=["status", "updated_at"])
        return cmd
    except Exception as exc:  # a bug must not leave the command looking unsent
        logger.exception("paytrigger_command_crashed key=%s", key)
        cmd.status = PayTriggerCommand.ST_UNKNOWN
        cmd.response_message = f"Tenga error: {type(exc).__name__}"[:255]
        cmd.save(update_fields=["status", "response_message", "updated_at"])
        return cmd

    if result.ok:
        cmd.status = PayTriggerCommand.ST_SENT
        cmd.sent_at = timezone.now()
    elif result.http_status is None and result.error.startswith("Network error"):
        cmd.status = PayTriggerCommand.ST_UNKNOWN
    else:
        cmd.status = PayTriggerCommand.ST_FAILED
    cmd.response_code = result.code
    cmd.response_message = (result.plain_error if not result.ok else result.message)[:255]
    cmd.response_data = result.data if isinstance(result.data, (dict, list)) else None
    cmd.save(update_fields=["status", "sent_at", "response_code", "response_message", "response_data", "updated_at"])
    _audit_command(cmd)
    return cmd


def _audit_command(cmd: PayTriggerCommand) -> None:
    from core.models import AuditLog

    action = {"enroll": AuditLog.ACTION_DEVICE_ENROLL, "update_repay": AuditLog.ACTION_DEVICE_UNLOCK,
              "remove_lock": AuditLog.ACTION_DEVICE_UNLOCK, "temp_unlock": AuditLog.ACTION_DEVICE_UNLOCK,
              }.get(cmd.endpoint, AuditLog.ACTION_DEVICE_LOCK)
    try:
        AuditLog.objects.create(action=action, object_type="PayTriggerCommand", object_id=str(cmd.pk),
                                target_model="paytrigger.PayTriggerCommand", target_id=cmd.key[:80],
                                detail={"endpoint": cmd.endpoint, "imei": cmd.imei, "contract": cmd.contract_number,
                                        "status": cmd.status, "code": cmd.response_code,
                                        "message": cmd.response_message}, reason=cmd.reason)
    except Exception:
        logger.exception("paytrigger_audit_failed cmd=%s", cmd.pk)


# ── enrolment, repayment, removal ────────────────────────────────────────────

def enroll(imei: str, *, expiration, order_num="", model="", ram=None, rom=None, cycle_type=None):
    """3.1 pre-enrolment, never locking at once: the phone locks only when the expiration passes."""
    if not expiration or expiration <= timezone.now():
        raise ValueError("PayTrigger needs a future expiration to enrol without locking at once (error 50022).")
    device = {"imei": imei, "expiration": to_ts(expiration), "orderNum": order_num or None, "model": model or None,
              "ram": str(ram) if ram else None, "rom": str(rom) if rom else None, "cycleType": cycle_type,
              "nextRepaymentTimeSwitch": True}
    return send_command(f"enroll:{imei}", "enroll", lambda: client().enroll([device], lock_immediately=False),
                        imei=imei, contract_number=order_num, body={"imeiInfo": [device], "preLockFlag": False},
                        reason="Handover: enrol phone in PayTrigger")


def repayment_body(contract) -> dict | None:
    """Upya's own figures for one contract, as the 3.3 fields. None when there is nothing safe to send."""
    imei = (contract.serial_number or "").strip()
    access_end = contract.next_status_update
    if not imei or not access_end or access_end <= timezone.now():
        return None  # behind on payments: the phone should stay as PayTrigger has it
    return {"imei": imei, "next_repay_time": to_ts(access_end), "repayed_amt": money(contract.total_paid),
            "total_amt": money(contract.total_cost), "next_repay_amt": money(contract.recurrent_payment or contract.min_payment),
            "currency": currency(), "order_num": contract.contract_number, "description": "Upya repayment update"}


def sync_repayment(contract):
    body = repayment_body(contract)
    if body is None:
        return None
    key = f"repay:{contract.contract_number}:{body['repayed_amt']}:{body['next_repay_time']}"
    return send_command(key, "update_repay", lambda: client().update_repayment(**body), imei=body["imei"],
                        contract_number=contract.contract_number, body=body,
                        reason="Upya recorded a payment; extend PayTrigger's lock date to Upya's access end")


def remove_after_payoff(contract):
    imei = (contract.serial_number or "").strip()
    if not imei or contract.status != "PAIDOFF":
        return None
    return send_command(f"remove:{contract.contract_number}:{imei}", "remove_lock",
                        lambda: client().remove_lock(imei=imei), imei=imei, contract_number=contract.contract_number,
                        body={"imei": imei}, reason="Upya reports the contract paid off; remove the lock")


def paytrigger_contracts():
    """Real, signed Upya contracts on Tecno, Infinix or itel phones."""
    from upya_sync.models import UpyaContract
    from upya_sync.reporting import reviewed, NOT_SIGNED

    rows = reviewed().exclude(onboarding_status__in=NOT_SIGNED).exclude(serial_number="")
    return [c for c in rows if is_transsion(c.manufacturer, c.product_name, c.deal_name)]


def sync_repayments() -> dict:
    """Pass Upya's latest payments and payoffs to PayTrigger. Held, not sent, while commands are off."""
    counts = {"contracts": 0, "repayments": 0, "removals": 0, "skipped": 0}
    if not (reads_enabled() and getattr(settings, "PAYTRIGGER_REPAYMENT_SYNC", False)):
        return counts
    for contract in paytrigger_contracts():
        counts["contracts"] += 1
        if contract.status == "PAIDOFF":
            counts["removals"] += bool(remove_after_payoff(contract))
        elif contract.status in ("ENABLED", "LOCKED"):
            if sync_repayment(contract):
                counts["repayments"] += 1
            else:
                counts["skipped"] += 1
    return counts


# ── reading status ───────────────────────────────────────────────────────────

def read_status(imeis: list[str]) -> tuple[dict, int, str]:
    """Batch status reads (3.12), 100 phones a call. Returns ({imei: data}, calls used, error)."""
    found, calls, error = {}, 0, ""
    for start in range(0, len(imeis), MAX_BATCH):
        chunk = imeis[start:start + MAX_BATCH]
        result = client().batch_lock_state(chunk)
        calls += 1
        if not result.ok:
            error = result.plain_error
            break
        for row in result.data or []:
            if isinstance(row, dict) and row.get("imei"):
                found[str(row["imei"])] = row
                record_device_state(row, "read")
    return found, calls, error


def reconcile() -> PayTriggerReconciliationRun:
    """Compare every PayTrigger phone with Upya's record. Reads only: it changes nothing in PayTrigger."""
    run = PayTriggerReconciliationRun.objects.create()
    if not reads_enabled():
        run.error = "PayTrigger is switched off in Tenga."
        run.finished_at = timezone.now()
        run.save()
        return run
    contracts = {c.serial_number.strip(): c for c in paytrigger_contracts()
                 if c.status in ("ENABLED", "LOCKED", "PAIDOFF")}
    found, run.calls_used, run.error = read_status(sorted(contracts))
    now = timezone.now()
    issues = []
    if not run.error:
        for imei, contract in contracts.items():
            row = found.get(imei)
            if row is None:
                if contract.status != "PAIDOFF":
                    issues.append((PayTriggerReconciliationIssue.KIND_NOT_IN_PAYTRIGGER, contract, imei, contract.status, "not found"))
                continue
            device = PayTriggerDevice.objects.get(imei=imei)
            removed = device.server_state == 5000
            if contract.status == "PAIDOFF" and not removed:
                issues.append((PayTriggerReconciliationIssue.KIND_NOT_REMOVED_AFTER_PAYOFF, contract, imei, "PAIDOFF", device.state_text))
            if contract.status != "PAIDOFF" and removed:
                issues.append((PayTriggerReconciliationIssue.KIND_REMOVED_WHILE_OWING, contract, imei, contract.status, "removable"))
            paid_up = contract.next_status_update and contract.next_status_update > now
            if device.mobile_locked and paid_up and contract.status == "ENABLED":
                issues.append((PayTriggerReconciliationIssue.KIND_LOCKED_BUT_PAID, contract, imei,
                               f"access to {contract.next_status_update:%d %b %Y}", "locked"))
            if (contract.status != "PAIDOFF" and not removed and contract.next_status_update and device.expiration
                    and abs(device.expiration - contract.next_status_update) > EXPIRATION_TOLERANCE):
                issues.append((PayTriggerReconciliationIssue.KIND_EXPIRATION_MISMATCH, contract, imei,
                               f"{contract.next_status_update:%d %b %Y %H:%M}", f"{device.expiration:%d %b %Y %H:%M}"))
            if device.order_num and device.order_num != contract.contract_number:
                issues.append((PayTriggerReconciliationIssue.KIND_ORDER_MISMATCH, contract, imei,
                               contract.contract_number, device.order_num))
    PayTriggerReconciliationIssue.objects.bulk_create([
        PayTriggerReconciliationIssue(run=run, kind=kind, contract_number=c.contract_number, imei=imei,
                                      tenga_value=str(tv)[:120], paytrigger_value=str(pv)[:120])
        for kind, c, imei, tv, pv in issues])
    run.phones_checked = len(contracts)
    run.issues_found = len(issues)
    run.finished_at = timezone.now()
    run.save()
    return run


# ── callbacks ────────────────────────────────────────────────────────────────

def callback_fingerprint(body: dict) -> str:
    parts = [str(body.get(k)) for k in ("notifyType", "deviceTag", "imei", "state", "mobileStatus", "serverState",
                                         "expiration", "activeTime", "clientRemoveTime", "serverRemoveTime", "tip")]
    return hashlib.sha256("|".join(parts).encode()).hexdigest()


def handle_callback(body: dict, verified: bool) -> tuple[PayTriggerCallback, bool]:
    """Store a callback once. Only a verified one changes Tenga's record of the phone."""
    fingerprint = callback_fingerprint(body)
    now = timezone.now()
    with transaction.atomic():
        cb, created = PayTriggerCallback.objects.select_for_update().get_or_create(
            fingerprint=fingerprint, defaults={
                "verified": verified, "notify_type": _int_or_none(body.get("notifyType")),
                "imei": str(body.get("imei") or "")[:20], "device_tag": str(body.get("deviceTag") or "")[:20],
                "order_num": str(body.get("orderNum") or "")[:60], "payload": body})
        if not created:
            cb.times_received += 1
            cb.last_received_at = now
            if verified and not cb.verified:
                cb.verified, created = True, True  # first verified copy: process it now
            cb.save(update_fields=["times_received", "last_received_at", "verified"])
        if not created:
            return cb, False
        if not verified:
            cb.outcome = "not verified: recorded only"
        elif cb.notify_type == 4000:
            cb.outcome = "strong-lock limit reached: recorded for HQ"
        else:
            device = record_device_state(body, "callback")
            cb.outcome = "device updated" if device else "unknown device: recorded only"
        cb.save(update_fields=["outcome"])
    return cb, True
