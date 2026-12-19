"""Turns a Tenga offer into an Upya deal that can be used for contracts.

Upya's create-contract call takes a customer and a deal, but no phone and no
price. A percentage deal ("12-month, 130% markup") is therefore not enough: it
made real contracts with no total. Each phone and plan length gets its own
fixed-price deal, read back from Upya and compared before it may be used.

A deal is never edited. A new price is a new pricing version and a new deal, so
signed contracts keep theirs.
"""
from __future__ import annotations

from datetime import timedelta
from decimal import ROUND_UP, Decimal

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from .client import UpyaError, UpyaManageClient, UpyaNotConfigured, manage_configured
from .models import UpyaDeal, UpyaOfferDeal, UpyaRecord

TOLERANCE = Decimal("1")
STUCK_AFTER = timedelta(minutes=5)
EVERY_DAYS = {"daily": 30, "weekly": 7, "monthly": 30}


def publishing_allowed() -> bool:
    """Creating deals is switched on separately from creating contracts."""
    return manage_configured() and bool(getattr(settings, "UPYA_DEALS_ENABLED", False))


# ── what Tenga asks for ──────────────────────────────────────────────────────

def upya_terms(quote) -> dict:
    """The quote in Upya's shape. Daily plans are billed per 30 days with the daily payment as the minimum,
    which is how our existing Upya contracts work."""
    every = EVERY_DAYS[quote.frequency]
    if quote.frequency == "daily":
        recurring, smallest = quote.installment * 30, quote.installment
    else:
        recurring = quote.installment
        smallest = (recurring / every).quantize(Decimal("1"), rounding=ROUND_UP)
    return {"total": quote.contract_total, "deposit": quote.deposit, "recurring": recurring,
            "every_days": every, "min_payment": smallest, "upfront_days": quote.unlock_days}


def house_rules(term_months: int) -> dict:
    """Rules copied from the deal Upya already uses for this plan length, so new deals behave like current ones."""
    current = UpyaDeal.objects.filter(name__iexact=f"{term_months}-month", status__iexact="Active").first()
    if current is None:
        return {}
    return {k: current.raw[k] for k in ("backPay", "noApprovalNeeded", "noQuestionnaireNeeded") if current.raw.get(k) is not None}


def deal_name(offer, term: int, version: int) -> str:
    """Readable, and unique: after a timeout this name is how we find out whether the deal was made."""
    return f"{offer.display_name} {offer.specs} {term}-month (Tenga {offer.pk}-{term}-{version}-{offer.upya_product_reference})"


def problems(offer, quote) -> list[str]:
    out = list(quote.errors)
    reference = offer.upya_product_reference
    if not reference:
        out.append("Choose the matching Upya phone first.")
    else:
        product = UpyaRecord.objects.filter(kind="products", number=reference).first()
        if product is None:
            out.append("That phone is no longer in Upya.")
        elif product.status and product.status.lower() != "active":
            out.append(f"That phone is {product.status.lower()} in Upya.")
    if not house_rules(quote.term_months):
        out.append(f"Upya has no active {quote.term_months}-month deal to copy the rules from.")
    return out


def plans(offer) -> list[dict]:
    """Every plan length on sale for one phone, with its Upya deal if there is one for today's price."""
    from deals.quote import plan_options

    made = {d.term_months: d for d in offer.upya_deals.filter(
        pricing_version=offer.pricing_version, product_reference=offer.upya_product_reference)}
    return [{"quote": q, "terms": upya_terms(q), "deal": made.get(q.term_months), "problems": problems(offer, q)}
            for q in plan_options(offer)]


def same_price(row: UpyaOfferDeal, terms: dict) -> bool:
    return (row.total, row.deposit, row.recurring, row.every_days) == (
        terms["total"], terms["deposit"], terms["recurring"], terms["every_days"])


def is_ready(offer) -> bool:
    rows = plans(offer)
    return bool(rows) and all(r["deal"] and r["deal"].status == UpyaOfferDeal.VERIFIED and same_price(r["deal"], r["terms"])
                              for r in rows)


def _payload(offer, quote) -> dict:
    t = upya_terms(quote)
    return {
        "type": "PAYG", "dealName": deal_name(offer, quote.term_months, offer.pricing_version),
        "description": "Created by Tenga", "productReference": offer.upya_product_reference, "ccy": "MWK",
        "totalCost": float(t["total"]),
        "externalId": f"tenga-deal:{offer.pk}:{quote.term_months}:{offer.pricing_version}:{offer.upya_product_reference}",
        "pricingSchedule": {
            "upfrontPayment": float(t["deposit"]), "upfrontDays": t["upfront_days"],
            "recurrentPayment": float(t["recurring"]), "freq": t["every_days"], "minPayment": float(t["min_payment"])},
        **house_rules(quote.term_months),
    }


# ── creating and checking ────────────────────────────────────────────────────

class UpyaDealWriter:
    def __init__(self, session=None):
        self._reader = UpyaManageClient(session=session, max_retries=2)
        self._once = UpyaManageClient(session=session, max_retries=0)

    def find(self, name: str) -> list[dict]:
        return [d for d in self._reader.search_page("deals", {"dealName": name}, per_page=5).data if d.get("dealName") == name]

    def read(self, number: str) -> dict:
        found = [d for d in self._reader.search_page("deals", {"dealNumber": number}, per_page=10).data
                 if str(d.get("dealNumber")) == number]
        return max(found, key=lambda d: int(d.get("dealVersion") or 0)) if found else {}

    def create(self, payload: dict) -> str:
        if not publishing_allowed():
            raise UpyaNotConfigured("Creating Upya deals is switched off on this server.")
        raw = self._once._request("POST", "/deals", json=payload)
        data = raw.get("data", raw) if isinstance(raw, dict) else {}
        return str((data or {}).get("dealNumber") or "")


def _save_read_back(record: dict) -> UpyaDeal:
    from .linking import deal_fields

    return UpyaDeal.objects.update_or_create(
        deal_number=str(record["dealNumber"]), defaults={**deal_fields(record), "synced_at": timezone.now()})[0]


def compare(row: UpyaOfferDeal, deal: UpyaDeal) -> list[str]:
    """Each way Upya's saved deal differs from what Tenga will show the customer."""
    out = []
    for words, ours, theirs in (("total", row.total, deal.total_cost), ("deposit", row.deposit, deal.upfront),
                                ("repayment", row.recurring, deal.recurring)):
        if theirs is None or abs(ours - theirs) > TOLERANCE:
            out.append(f"{words} MWK {ours:,.0f} here, {'none' if theirs is None else format(theirs, ',.0f')} in Upya")
    if deal.every_days != row.every_days:
        out.append(f"repaid every {row.every_days} days here, {deal.every_days or 'unknown'} in Upya")
    days = (deal.raw.get("pricingSchedule") or {}).get("upfrontDays")
    if days != row.upfront_days:
        out.append(f"deposit gives {row.upfront_days} days here, {'unknown' if days is None else days} in Upya")
    if deal.product_reference != row.product_reference:
        out.append("a different phone in Upya")
    if (deal.currency or "MWK") != "MWK":
        out.append(f"currency {deal.currency} in Upya")
    if deal.status.lower() not in ("", "active"):
        out.append(f"deal is {deal.status.lower()} in Upya")
    return out


def _finish(row, status, *, number="", error="", request_id=""):
    row.status, row.last_error, row.last_request_id = status, error[:300], (request_id or "")[:80]
    if number:
        row.deal_number = number
    if status == UpyaOfferDeal.VERIFIED:
        row.verified_at = timezone.now()
    row.save()
    return row


def verify(row: UpyaOfferDeal, number: str, writer=None) -> UpyaOfferDeal:
    """Read the deal from Upya now and decide whether it may be used."""
    writer = writer or UpyaDealWriter()
    try:
        record = writer.read(number)
    except UpyaError as exc:
        return _finish(row, UpyaOfferDeal.CHECKING, number=number, error=str(exc), request_id=exc.request_id)
    if not record:
        return _finish(row, UpyaOfferDeal.CHECKING, number=number, error="Upya does not show this deal yet.")
    deal = _save_read_back(record)
    row.deal_version = deal.version
    wrong = compare(row, deal)
    if wrong:
        return _finish(row, UpyaOfferDeal.DIFFERENT, number=number, error="Differs: " + "; ".join(wrong))
    _finish(row, UpyaOfferDeal.VERIFIED, number=number)
    from .outbox import resume_held

    resume_held(application__deal=row.offer)
    return row


def prepare(offer, quote, user=None) -> UpyaOfferDeal:
    t = upya_terms(quote)
    row, _ = UpyaOfferDeal.objects.get_or_create(
        offer=offer, term_months=quote.term_months, pricing_version=offer.pricing_version,
        product_reference=offer.upya_product_reference,
        defaults={"total": t["total"], "deposit": t["deposit"], "recurring": t["recurring"], "every_days": t["every_days"],
                  "upfront_days": t["upfront_days"], "created_by": user})
    if not same_price(row, t):
        raise ValueError("This price changed without a new version. Save the price again, then retry.")
    return row


def publish(offer, term_months: int, *, user=None, writer=None) -> UpyaOfferDeal:
    """Create the deal in Upya at most once, then read it back.

    Order matters: look first, create only when Upya has no deal with this name, and
    after a lost answer stop. The next press looks again instead of creating again.
    """
    from deals.quote import quote_for_deal

    quote = quote_for_deal(offer, term_months=term_months)
    blocked = problems(offer, quote)
    if blocked:
        raise ValueError(blocked[0])
    if not publishing_allowed():
        raise ValueError("Creating Upya deals is switched off on this server.")
    row = prepare(offer, quote, user)
    with transaction.atomic():
        row = UpyaOfferDeal.objects.select_for_update().get(pk=row.pk)
        busy = row.status == UpyaOfferDeal.SENDING and row.updated_at > timezone.now() - STUCK_AFTER
        if busy or row.status == UpyaOfferDeal.VERIFIED:
            return row
        row.status = UpyaOfferDeal.SENDING
        row.save(update_fields=["status", "updated_at"])

    writer = writer or UpyaDealWriter()
    payload = _payload(offer, quote)
    try:
        found = writer.find(payload["dealName"])
        if len({d.get("dealNumber") for d in found}) > 1:
            return _finish(row, UpyaOfferDeal.DIFFERENT, error="Upya has more than one deal with this name. Remove the extra one there.")
        number = str(found[0]["dealNumber"]) if found else writer.create(payload)
    except UpyaError as exc:
        refused = exc.status is not None and 400 <= exc.status < 500
        return _finish(row, UpyaOfferDeal.FAILED if refused else UpyaOfferDeal.CHECKING,
                       error=str(exc) + ("" if refused else " Press Check to see whether it was created."), request_id=exc.request_id)
    if not number:
        return _finish(row, UpyaOfferDeal.CHECKING, error="Upya gave no deal number. Press Check to look again.")
    return verify(row, number, writer)


def adopt(offer, term_months: int, number: str, *, user=None, writer=None) -> UpyaOfferDeal:
    """Use a deal someone made by hand in Upya. Reads only, with the same comparison."""
    from deals.quote import quote_for_deal

    quote = quote_for_deal(offer, term_months=term_months)
    if quote.errors or not offer.upya_product_reference:
        raise ValueError((list(quote.errors) or ["Choose the matching Upya phone first."])[0])
    return verify(prepare(offer, quote, user), number, writer)


def deal_for(application) -> UpyaOfferDeal | None:
    """The checked deal for exactly the phone, plan and price version this customer was quoted."""
    if not application.deal_id:
        return None
    return UpyaOfferDeal.objects.filter(
        offer_id=application.deal_id, term_months=application.term_months or 12,
        pricing_version=application.quote_pricing_version or application.deal.pricing_version,
        product_reference=application.deal.upya_product_reference,
        status=UpyaOfferDeal.VERIFIED).first()
