"""One status vocabulary for merchants, reviewers and HQ.

Maps the stored application status to a label, a tone and the next action, and
builds the journey shown on detail pages. Read-only: it never changes state and
never reports a step as done unless the record says so.
"""

from __future__ import annotations

from dataclasses import dataclass

from .flow_helpers import MERCHANT_DRAFT_STATUSES


@dataclass(frozen=True)
class Status:
    key: str
    label: str
    tone: str          # neutral | info | action | success | danger
    next_action: str   # what the merchant should do; blank when nothing is needed
    stage: int         # index into STAGES


STAGES = ("Application", "Submitted", "Review", "Decision", "Contract and phone", "Activated")

_DRAFT = Status("draft", "Draft", "neutral", "Finish the application", 0)
_SETUP = Status("setup", "Set up contract", "action", "Continue setup", 4)

_BY_STATUS = {
    **{s: _DRAFT for s in MERCHANT_DRAFT_STATUSES},
    "correction_requested": Status("needs_edit", "Needs edit", "action", "Fix and send back", 2),
    "sent_back": Status("needs_edit", "Needs edit", "action", "Fix and send back", 2),
    "under_review": Status("under_review", "Under review", "info", "", 2),
    "approved": Status("approved", "Approved", "success", "Set up the contract", 4),
    "approved_pending_device_lock": Status("approved", "Approved", "success", "Enter the IMEI", 4),
    "imei_required": Status("approved", "Approved", "success", "Enter the IMEI", 4),
    **{s: _SETUP for s in ("contract_terms", "contract_signature", "imei_entry", "contract_creating",
                           "warranty_check", "locking", "device_locked")},
    "deposit_pending": Status("deposit", "Deposit due", "action", "Collect the deposit", 4),
    "active_contract": Status("active", "Active", "success", "", 6),
    "contract_complete": Status("active", "Active", "success", "", 6),
    "completed": Status("completed", "Completed", "success", "", 6),
    "rejected": Status("rejected", "Rejected", "danger", "", 3),
    "cancelled": Status("archived", "Archived", "neutral", "", 0),
}
_WAITING = Status("pending_review", "Waiting for review", "info", "", 2)


def status_for(application) -> Status:
    if application.status in ("submitted", "pending_review", "resubmitted"):
        return _BY_STATUS["under_review"] if application.claimed_by_id else _WAITING
    return _BY_STATUS.get(application.status, Status(application.status, application.get_status_display(), "neutral", "", 0))


def journey(application) -> list[dict]:
    """Stages with state done | current | stopped | todo and a real timestamp where one is stored."""
    status = status_for(application)
    contract = getattr(application, "contract", None)
    times = (application.created_at, application.submitted_at, application.claimed_at, application.reviewed_at,
             getattr(contract, "created_at", None), getattr(contract, "completed_at", None))
    stopped = status.key in ("rejected", "archived")
    rows = []
    for i, label in enumerate(STAGES):
        state = "done" if i < status.stage else "current" if i == status.stage else "todo"
        if state == "current" and stopped:
            state = "stopped"
        rows.append({"label": label, "state": state, "at": times[i] if state in ("done", "stopped") else None,
                     "note": (status.next_action or status.label) if state == "current" else ""})
    return rows


DEVICE_CONTROL = {
    # lock_status: (headline, tone, explanation)
    "not_enrolled": ("Not registered", "neutral", "This phone is not registered with device management yet."),
    "enrollment_pending": ("Registering", "info", "Waiting for the provider to confirm registration."),
    "enrolled": ("Registered", "success", "Registered with device management. The phone is not locked."),
    "active": ("Registered", "success", "Device management is active. The phone is not locked."),
    "lock_pending": ("Locking", "info", "Lock requested. Waiting for the provider to confirm it."),
    "locked": ("Locked", "danger", "The provider reports this phone as locked."),
    "unlock_pending": ("Unlocking", "info", "Unlock requested. Waiting for the provider to confirm it."),
    "unlocked": ("Unlocked", "success", "The provider reports this phone as unlocked."),
    "released": ("Released", "success", "Device management has been removed from this phone."),
    "failed": ("Request failed", "danger", "The last device request did not go through. The phone is unchanged. HQ can try again."),
    "unknown": ("Not confirmed", "neutral", "The provider has not reported a state for this phone."),
}
_PROVIDER_CONFIRMED = {"locked", "unlocked", "enrolled", "active", "released"}


def device_control(profile) -> dict:
    """Registration, management and lock state, always separate from activation."""
    key = profile.lock_status if profile else "not_enrolled"
    title, tone, text = DEVICE_CONTROL.get(key, DEVICE_CONTROL["unknown"])
    synced = getattr(profile, "last_sync_at", None)
    simulated = bool(profile and profile.lock_provider == profile.PROVIDER_MOCK)
    if key in _PROVIDER_CONFIRMED and not synced:
        # A stored state without a provider sync is a record, not a confirmation.
        tone, text = "info", "Recorded in Tenga. Waiting for the provider to confirm it."
    return {"key": key, "title": title, "tone": tone, "text": text, "synced_at": synced, "simulated": simulated}
