"""Navigation for already assigned cases. Only the existing views can record decisions."""

STAGES = (
    ("sales_review_summary", "Overview", ("summary_clear",)),
    ("sales_identity_check", "Identity", ("identity_signature_matches", "identity_info_matches")),
    ("sales_address_check", "Address", (
        "location_neighbour_spoken", "location_confirmed", "location_traceable", "location_address_clear",
    )),
    ("sales_customer_call", "Customer call", (
        "customer_spoken", "customer_intro_done", "customer_confirmed_application",
        "customer_confirmed_device", "customer_confirmed_deposit", "customer_confirmed_repayment",
        "customer_understands_direct_payment", "customer_understands_nonpayment",
    )),
    ("sales_income_check", "Income", (
        "income_understood", "income_contact_spoken", "income_confirmed",
        "income_source_dependable", "income_contact_confident",
    )),
    ("sales_final_review", "Final review", ()),
)


def next_review_stage(app):
    review = getattr(app, "underwriter_review", None)
    if not review or not app.claimed_by_id or review.underwriter_id != app.claimed_by_id:
        return STAGES[0][:2]
    for route, label, fields in STAGES:
        if not fields or any(getattr(review, field, None) is None for field in fields):
            return route, label
