"""The figures an underwriter reads to the customer on the call, in plain words.

Read-only. Uses the agreed quote snapshot when there is one, otherwise the
application's own calculated figures. Missing figures are said to be missing,
never guessed.
"""
from core.templatetags.ts_filters import format_mwk

_EVERY = {"daily": "Daily payment", "weekly": "Weekly payment", "monthly": "Monthly payment"}


def call_hints(app) -> dict:
    q = app.quote_snapshot or {}
    device = str(app.deal) if getattr(app, "deal_id", None) else ""
    deposit = app.calculated_deposit_amount
    if q.get("installment") and q.get("installment_count"):
        label = _EVERY.get(q.get("frequency"), "Payment")
        payment = f"{label} {format_mwk(q['installment'])}, {q['installment_count']} payments"
        if q.get("term_months"):
            payment += f" over {q['term_months']} months"
        final = q.get("final_installment")
        if final and final != q["installment"]:
            payment += f". Last payment {format_mwk(final)}"
    elif app.calculated_daily_payment:
        payment = f"Daily payment {format_mwk(app.calculated_daily_payment)}"
    else:
        payment = ""
    total = app.calculated_total_loan
    if payment and total:
        payment += f". Total to pay {format_mwk(total)}"
    return {
        "device_hint": f"Say: {device}" if device else "No phone selected on this application",
        "deposit_hint": f"Say: {format_mwk(deposit)}" if deposit else "No deposit recorded on this application",
        "payment_hint": f"Say: {payment}" if payment else "No payment plan recorded on this application",
    }
