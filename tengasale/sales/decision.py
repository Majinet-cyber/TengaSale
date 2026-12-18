"""The final review's "Before you decide" brief.

Read-only. Gathers, in plain words, everything that should make a reviewer
pause before approving: what blocks approval outright, the answers recorded as
"No", evidence that is missing or unverified, fields flagged for correction,
existing loans, and review steps nobody answered. It never decides anything;
the reviewer does, and the server still enforces every approval rule.
"""
from .evidence import MISSING, UNVERIFIED, _STEP_FIELDS, evidence

# Plain words for each recorded check. A "No" here is a concern.
QUESTIONS = {
    "summary_clear": "Application summary is clear",
    "identity_signature_matches": "Signature matches",
    "identity_info_matches": "ID matches what was entered",
    "identity_selfie_matches": "Selfie matches the ID",
    "identity_images_clear": "Photos are clear",
    "location_neighbour_spoken": "Spoke to a neighbour",
    "location_confirmed": "Address confirmed",
    "location_traceable": "Address can be traced",
    "location_address_clear": "Address is clear",
    "customer_spoken": "Spoke to the customer",
    "customer_confirmed_application": "Customer confirmed the application",
    "customer_confirmed_device": "Customer confirmed the phone",
    "guarantor_spoken": "Spoke to the next of kin",
    "guarantor_confirmed_customer": "Next of kin confirmed the customer",
    "guarantor_confident_repayment": "Next of kin confident about repayment",
    "income_understood": "Income is understood",
    "income_contact_spoken": "Spoke to the income contact",
    "income_confirmed": "Income confirmed",
}


# The check that verifies each evidence row; a "No" there is already a concern.
_EVIDENCE_CHECK = {
    "National ID and photo": ("identity_info_matches", "identity_selfie_matches", "identity_images_clear"),
    "Phone number": ("customer_spoken",),
    "Address": ("location_confirmed",),
    "Income": ("income_confirmed",),
    "Next of kin": ("guarantor_confirmed_customer",),
    "Signature": ("identity_signature_matches",),
}


def decision_brief(app, review, *, total_steps=6, flagged=0, exposure=None, imei_blocked=False):
    """Return {"headline", "tone", "blockers", "concerns", "gaps", "unanswered"}.

    tone is "ok" (nothing outstanding), "check" (things to look at) or "stop"
    (approval is blocked).
    """
    blockers = []
    if imei_blocked:
        blockers.append("The phone's IMEI does not match the selected phone. Approval is blocked until it is overridden.")

    concerns = [text for field, text in QUESTIONS.items() if getattr(review, field, None) is False]
    if exposure is not None and getattr(exposure, "get", None) and exposure.get("has_exposure"):
        active = len(exposure.get("active_contracts") or [])
        overdue = len(exposure.get("overdue_contracts") or [])
        if overdue:
            concerns.append(f"Customer has {overdue} overdue contract{'s' if overdue != 1 else ''}")
        elif active:
            concerns.append(f"Customer already has {active} active contract{'s' if active != 1 else ''}")

    gaps = []
    for row in evidence(app, review):
        if row["state"] == MISSING:
            gaps.append(f"{row['label']}: not provided")
        elif row["state"] == UNVERIFIED and not any(
                getattr(review, f, None) is False for f in _EVIDENCE_CHECK.get(row["label"], ())):
            gaps.append(f"{row['label']}: not verified yet")
    if flagged:
        gaps.append(f"{flagged} field{'s' if flagged != 1 else ''} flagged for correction")

    labels = [label for label in _STEP_FIELDS if label != "Final review" and (total_steps == 7 or label != "Guarantor call")]
    unanswered = [label for label in labels if all(getattr(review, f, None) is None for f in _STEP_FIELDS[label])]

    if blockers:
        tone, headline = "stop", "Approval is blocked"
    elif concerns or gaps or unanswered:
        count = len(concerns) + len(gaps) + len(unanswered)
        tone, headline = "check", f"Check {count} thing{'s' if count != 1 else ''} before approving"
    else:
        tone, headline = "ok", "Everything is answered and verified"
    return {"headline": headline, "tone": tone, "blockers": blockers, "concerns": concerns,
            "gaps": gaps, "unanswered": unanswered}
