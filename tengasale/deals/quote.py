"""The one Tenga quote calculation.

HQ pricing previews, the merchant offer, the underwriter case, the public catalogue
and contract generation all call quote_for_deal(); nobody re-derives prices.

Terms (all MWK, Decimal):
  cash_price      – published cash selling price (merchant settlement basis)
  reference_total – the 12-month total = cash_price x loan_multiplier
  term discount   – HQ's sale discount for the plan length chosen at sale (3 or 6
                    months cost less than 12); never the early-settlement discount
                    of an existing contract, which is calculated separately.
  contract_total  – what the customer pays in total = reference_total less the term discount
  deposit         – contract_total x deposit_percent, paid up front (part of the total)
  amount_financed – contract_total - deposit, paid by scheduled instalments
  instalments     – installment_count equal whole-kwacha payments; the final one carries
                    the rounding remainder, so deposit + all instalments == contract_total.

The multiplier and deposit % are the HQ-configured values stored on the offer; this
module imposes no default of its own. Existing contracts keep their stored figures and
are never recalculated from an offer.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal

from core.commercial import ALLOWED_CONTRACT_TERMS, normalize_term_months

CENT = Decimal("0.01")
KWACHA = Decimal("1")
DAYS_PER_MONTH = 30  # existing Tenga convention (core.commercial daily repayment)
WEEKS_PER_TERM = {3: 13, 6: 26, 12: 52}


def _money(value) -> Decimal:
    try:
        return Decimal(str(value if value not in (None, "") else 0)).quantize(CENT, rounding=ROUND_HALF_UP)
    except Exception:
        return Decimal("0.00")


def parse_term_discounts(raw) -> dict[int, Decimal]:
    """{"3": "25", ...} -> {3: Decimal("25")}; ignores unknown terms and junk."""
    out = {}
    for key, value in (raw or {}).items():
        try:
            term, pct = int(key), Decimal(str(value))
        except Exception:
            continue
        if term in ALLOWED_CONTRACT_TERMS:
            out[term] = pct
    return out


def term_total(reference_total: Decimal, discount_percent) -> Decimal:
    pct = Decimal(str(discount_percent or 0))
    return (reference_total * (Decimal("100") - pct) / Decimal("100")).quantize(CENT, rounding=ROUND_HALF_UP)


def term_plan_problems(cash_price, loan_multiplier, term_discounts) -> list[str]:
    """Why a set of plan prices may not be published. Shorter plans must cost less."""
    discounts = parse_term_discounts(term_discounts)
    raw_keys = {str(k) for k in (term_discounts or {})}
    problems = []
    if raw_keys - {str(t) for t in discounts}:
        problems.append("Plan lengths must be 3, 6 or 12 months.")
    if not discounts:
        return problems
    for term, pct in sorted(discounts.items()):
        if not Decimal("0") <= pct < Decimal("100"):
            problems.append(f"The {term}-month discount must be between 0% and 99%.")
    if 12 in discounts and discounts[12] != 0:
        problems.append("The 12-month plan is the reference price: its discount must be 0%.")
    reference = _money(cash_price) * Decimal(str(loan_multiplier or 0))
    totals = [(term, term_total(reference, pct)) for term, pct in sorted(discounts.items())]
    for (short, short_total), (long, long_total) in zip(totals, totals[1:]):
        if short_total >= long_total:
            problems.append(f"The {short}-month total must be lower than the {long}-month total.")
    return problems


def installment_count(frequency: str, term_months: int) -> int:
    if frequency == "monthly":
        return term_months
    if frequency == "weekly":
        return WEEKS_PER_TERM.get(term_months, round(term_months * 52 / 12))
    return term_months * DAYS_PER_MONTH


@dataclass(frozen=True)
class Quote:
    deal_id: int | None
    pricing_version: int
    label: str
    cash_price: Decimal
    loan_multiplier: Decimal
    contract_total: Decimal
    deposit_percent: Decimal
    deposit: Decimal
    amount_financed: Decimal
    frequency: str
    term_months: int
    installment_count: int
    installment: Decimal
    final_installment: Decimal
    total_payable: Decimal
    daily_equivalent: Decimal
    monthly_equivalent: Decimal
    procurement_cost: Decimal | None = None
    errors: tuple = field(default_factory=tuple)
    reference_total: Decimal = Decimal("0.00")
    term_discount_percent: Decimal = Decimal("0")
    unlock_days: int = 0

    @property
    def term_saving(self) -> Decimal:
        """Genuine saving against the 12-month total on the same offer and cash price."""
        return max(self.reference_total - self.contract_total, Decimal("0.00"))

    @property
    def is_valid(self) -> bool:
        return not self.errors

    @property
    def has_final_adjustment(self) -> bool:
        return self.final_installment != self.installment

    @property
    def frequency_label(self) -> str:
        return {"daily": "day", "weekly": "week", "monthly": "month"}.get(self.frequency, self.frequency)

    @property
    def daily_equivalent_is_estimate(self) -> bool:
        return self.frequency != "daily"

    @property
    def gross_margin(self) -> Decimal | None:
        """Cash price minus handset cost (internal, HQ only). Not profit."""
        if self.procurement_cost is None:
            return None
        return self.cash_price - self.procurement_cost

    def snapshot(self) -> dict:
        """JSON-safe snapshot stored on applications (excludes internal cost)."""
        data = asdict(self)
        data.pop("procurement_cost", None)
        data.pop("errors", None)
        return {key: (str(value) if isinstance(value, Decimal) else value) for key, value in data.items()}


def quote(*, cash_price, loan_multiplier, deposit_percent, term_months, frequency="daily",
          deal_id=None, pricing_version=0, label="", procurement_cost=None,
          term_discount_percent=0, unlock_days=0, extra_errors=()) -> Quote:
    errors = list(extra_errors)
    cash = _money(cash_price)
    multiplier = Decimal(str(loan_multiplier or 0))
    pct = Decimal(str(deposit_percent if deposit_percent not in (None, "") else 0))
    term = normalize_term_months(term_months)
    if cash <= 0:
        errors.append("No cash price is set.")
    if multiplier < 1:
        errors.append("Total-to-cash multiplier must be at least 1.")
    if not Decimal("0") <= pct < Decimal("100"):
        errors.append("Deposit must be between 0% and 99%.")
    if term not in ALLOWED_CONTRACT_TERMS:
        errors.append("Term must be 3, 6 or 12 months.")
    if frequency not in ("daily", "weekly", "monthly"):
        errors.append("Unknown instalment frequency.")
        frequency = "daily"

    discount_pct = Decimal(str(term_discount_percent or 0))
    if not Decimal("0") <= discount_pct < Decimal("100"):
        errors.append("Plan discount must be between 0% and 99%.")
        discount_pct = Decimal("0")
    reference = (cash * multiplier).quantize(CENT, rounding=ROUND_HALF_UP) if multiplier > 0 else Decimal("0.00")
    total = term_total(reference, discount_pct)
    deposit = (total * pct / Decimal("100")).quantize(CENT, rounding=ROUND_HALF_UP)
    financed = total - deposit
    count = installment_count(frequency, term)
    if count > 0 and financed > 0:
        # Whole kwacha per instalment, stored at 2 dp like every other amount.
        base = (financed / count).quantize(KWACHA, rounding=ROUND_DOWN).quantize(CENT)
        final = financed - base * (count - 1)
    else:
        base = final = Decimal("0.00")
    payable = deposit + base * (count - 1) + final if count else deposit
    days = term * DAYS_PER_MONTH
    daily_eq = (financed / days).quantize(KWACHA, rounding=ROUND_HALF_UP).quantize(CENT) if days else Decimal("0.00")
    monthly_eq = (financed / term).quantize(KWACHA, rounding=ROUND_HALF_UP).quantize(CENT) if term else Decimal("0.00")
    cost = _money(procurement_cost) if procurement_cost not in (None, "") else None
    return Quote(
        deal_id=deal_id, pricing_version=pricing_version, label=label,
        cash_price=cash, loan_multiplier=multiplier, contract_total=total, deposit_percent=pct,
        deposit=deposit, amount_financed=financed, frequency=frequency, term_months=term,
        installment_count=count, installment=base, final_installment=final, total_payable=payable,
        daily_equivalent=daily_eq, monthly_equivalent=monthly_eq, procurement_cost=cost,
        errors=tuple(errors), reference_total=reference, term_discount_percent=discount_pct,
        unlock_days=int(unlock_days or 0),
    )


def quote_for_deal(deal, *, cash_price=None, term_months=None, overrides=None) -> Quote:
    """Quote a catalogue offer. `overrides` lets the HQ editor preview unsaved values."""
    overrides = dict(overrides or {})
    discounts = overrides.pop("term_discounts", None)
    values = {
        "cash_price": deal.selling_price if cash_price is None else cash_price,
        "loan_multiplier": deal.loan_multiplier,
        "deposit_percent": deal.deposit_percent,
        "term_months": deal.term_months,
        "frequency": deal.installment_frequency,
        "procurement_cost": deal.procurement_cost,
    }
    values.update({k: v for k, v in overrides.items() if k in values})
    if term_months:
        values["term_months"] = term_months
    term = normalize_term_months(values["term_months"])
    offered = deal.offered_terms(discounts)
    extra = () if term in offered else (f"The {term}-month plan is not offered for this phone.",)
    return quote(
        deal_id=deal.pk, pricing_version=deal.pricing_version,
        label=deal.display_name + (f" · {deal.spec_label}" if deal.specs else ""),
        term_discount_percent=deal.term_discount_for(term, discounts) if not extra else 0,
        unlock_days=getattr(deal, "unlock_days", 0) or 0, extra_errors=extra,
        **values,
    )


def plan_options(deal, *, cash_price=None, overrides=None) -> list[Quote]:
    """One quote per offered plan length, shortest first (term buttons, HQ preview)."""
    discounts = (overrides or {}).get("term_discounts")
    return [quote_for_deal(deal, cash_price=cash_price, term_months=term, overrides=overrides)
            for term in deal.offered_terms(discounts)]
