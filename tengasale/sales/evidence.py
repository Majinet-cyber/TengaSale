"""What a reviewer has in front of them: verified, provided but unverified, or missing.

Read-only. "Verified" needs a provider result or a reviewer's recorded answer,
never just an uploaded file.
"""

VERIFIED, UNVERIFIED, MISSING = "verified", "unverified", "missing"


def _row(label, present, verified, by=""):
    state = MISSING if not present else VERIFIED if verified else UNVERIFIED
    text = {VERIFIED: by, UNVERIFIED: "Provided, not verified yet", MISSING: "Not provided"}[state]
    return {"label": label, "state": state, "text": text}


def evidence(app, review) -> list[dict]:
    kyc = app.kyc_status == "approved"
    matched = all((review.identity_info_matches, review.identity_selfie_matches, review.identity_images_clear))
    return [
        _row("National ID and photo", app.id_front_image and app.id_back_image and app.customer_face_image,
             kyc or matched, "Confirmed by identity check" if kyc else "Matched by the reviewer"),
        _row("Phone number", app.customer_phone, app.phone_verified or review.customer_spoken,
             "Code confirmed" if app.phone_verified else "Customer answered the call"),
        _row("Address", app.district, review.location_confirmed, "Confirmed by the reviewer"),
        _row("Income", app.exact_monthly_income, review.income_confirmed, "Confirmed by the reviewer"),
        _row("Next of kin", app.next_of_kin_1_name and app.next_of_kin_1_phone,
             review.guarantor_confirmed_customer, "Confirmed on the call"),
        _row("Signature", app.signature_image, review.identity_signature_matches, "Matched by the reviewer"),
    ]


_STEP_FIELDS = {
    "Overview": ("summary_clear",),
    "Identity": ("identity_signature_matches", "identity_info_matches", "identity_selfie_matches", "identity_images_clear"),
    "Address": ("location_neighbour_spoken", "location_confirmed", "location_traceable", "location_address_clear"),
    "Customer call": ("customer_spoken", "customer_confirmed_application", "customer_confirmed_device"),
    "Guarantor call": ("guarantor_spoken", "guarantor_confirmed_customer", "guarantor_confident_repayment"),
    "Income": ("income_understood", "income_contact_spoken", "income_confirmed"),
    "Final review": (),
}


def review_progress(review, step, total_steps=6) -> list[dict]:
    """Review steps. One is ticked only when the reviewer has saved an answer in it, not for being passed."""
    labels = [label for label in _STEP_FIELDS if total_steps == 7 or label != "Guarantor call"]
    return [{
        "number": number, "label": label, "current": number == step,
        "done": number != step and any(getattr(review, field, None) is not None for field in _STEP_FIELDS[label]),
    } for number, label in enumerate(labels, 1)]
