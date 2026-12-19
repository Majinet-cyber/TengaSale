"""When can the phone leave the shop? One answer, from verified state.

Demo mode keeps the local lifecycle: the merchant's lock and deposit taps are
simulations, clearly labelled. Connected mode never accepts a merchant tap as
evidence of remote state: lock comes from the device-lock provider profile,
deposit from confirmed ledger allocations, entitlement from Upya data.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from core.operating_mode import is_connected, is_demo


@dataclass
class Check:
    key: str
    label: str
    done: bool
    waiting_text: str = ""
    evidence: str = ""   # which system confirmed it


@dataclass
class Readiness:
    checks: list = field(default_factory=list)
    demo: bool = False
    manual_allowed: bool = False

    @property
    def ready(self) -> bool:
        return all(c.done for c in self.checks)

    @property
    def done_count(self) -> int:
        return sum(1 for c in self.checks if c.done)

    @property
    def percent(self) -> int:
        return int(100 * self.done_count / len(self.checks)) if self.checks else 0

    @property
    def next_check(self) -> Optional[Check]:
        return next((c for c in self.checks if not c.done), None)

    @property
    def headline(self) -> str:
        if self.ready:
            return "Ready to hand over"
        done = [c for c in self.checks if c.done]
        nxt = self.next_check
        if done and done[-1].key == "deposit" and nxt:
            return f"Deposit received. {nxt.waiting_text}"
        return nxt.waiting_text if nxt else ""


def _payment_contract(application):
    try:
        return application.payment_contract
    except Exception:
        return None


def _device_bound(contract, application) -> bool:
    imei = contract.imei_number or application.imei_number
    if not imei:
        return False
    if application.device_reservations.filter(identifier=imei, released_at__isnull=True).exists():
        return True
    # Records bound before reservations existed: accept only a recorded verified match.
    return bool(application.imei_number == imei and (application.imei_verified or application.imei_verification_status))


def _lock_confirmed(contract, demo, manual=False) -> tuple[bool, str]:
    if demo:
        return bool(contract.phone_locked), "demo simulation"
    if manual:
        return bool(contract.phone_locked), "merchant confirmation"
    try:
        from device_lock.models import DeviceLockProfile

        profile = DeviceLockProfile.objects.filter(contract=contract).first()
    except Exception:
        profile = None
    from upya_sync.linking import attached_unit, mirror_for

    unit = attached_unit(contract.application, contract.imei_number or contract.application.imei_number)
    # "lockable" only describes the phone type. Upya controls this unit once its contract has a date when access ends.
    mirror = mirror_for(contract.application)
    if unit and unit.status.upper() == "DEPLOYED" and unit.lockable and mirror and mirror.next_status_update:
        return True, f"Upya (read {unit.synced_at:%d %b %H:%M})"
    if profile and profile.lock_status in (
        DeviceLockProfile.STATUS_ENROLLED, DeviceLockProfile.STATUS_ACTIVE,
        DeviceLockProfile.STATUS_LOCKED, DeviceLockProfile.STATUS_UNLOCKED,
    ) and profile.last_sync_at:
        return True, f"lock provider ({profile.get_lock_status_display()})"
    return False, ""


def _deposit_confirmed(contract, application, demo, manual=False) -> tuple[bool, str]:
    if demo:
        return bool(contract.deposit_paid), "demo simulation"
    if manual and contract.deposit_paid:
        return True, "recorded payment"
    if is_connected():
        from upya_sync.linking import deposit_paid_in_upya

        if deposit_paid_in_upya(application):
            return True, "Upya"
    pc = _payment_contract(application)
    if pc is None:
        return False, ""
    if not pc.deposit_required:
        # An authorised zero-deposit offer: explicit zero on the contract, not a fake payment.
        return True, "zero-deposit offer"
    return bool(pc.deposit_complete), "confirmed payment allocation" if pc.deposit_complete else ""


def _entitlement_confirmed(contract, application) -> tuple[bool, str]:
    imei = contract.imei_number or application.imei_number
    if not imei:
        return False, ""
    try:
        from upya_sync.linking import attached_unit, mirror_for

        asset, mirror = attached_unit(application, imei), mirror_for(application)
    except Exception:
        asset = mirror = None
    if asset and asset.status.upper() == "DEPLOYED" and mirror and mirror.status == "ENABLED":
        return True, f"Upya (synced {asset.synced_at:%d %b %H:%M})"
    return False, ""


def readiness(contract) -> Readiness:
    application = contract.application
    demo = is_demo()
    manual = not is_connected()
    r = Readiness(demo=demo, manual_allowed=manual)
    r.checks.append(Check("terms", "Final terms accepted",
                          bool(contract.customer_terms_accepted or contract.terms_review_confirmed),
                          "Waiting for the customer to accept the final terms."))
    r.checks.append(Check("signature", "Contract signed", bool(contract.customer_contract_signature),
                          "Waiting for the contract signature."))
    r.checks.append(Check("device", "Approved phone matched", _device_bound(contract, application),
                          "Match the approved phone."))
    r.checks.append(Check("warranty", "Warranty checked", bool(contract.warranty_checked),
                          "Check the warranty."))
    lock_ok, lock_ev = _lock_confirmed(contract, demo, manual)
    r.checks.append(Check("lock", "Device control confirmed", lock_ok,
                          "Waiting for the device provider to confirm.", lock_ev))
    dep_ok, dep_ev = _deposit_confirmed(contract, application, demo, manual)
    r.checks.append(Check("deposit", "Deposit received", dep_ok,
                          "Waiting for the deposit to be confirmed.", dep_ev))
    if is_connected():
        ent_ok, ent_ev = _entitlement_confirmed(contract, application)
        r.checks.append(Check("entitlement", "Device entitlement on", ent_ok,
                              "Waiting for device confirmation.", ent_ev))
    return r
