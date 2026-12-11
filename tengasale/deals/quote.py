"""The one Tenga quote calculation.

HQ pricing previews, the merchant offer, the underwriter case, the public catalogue
and contract generation all call quote_for_deal(); nobody re-derives prices.

Terms (all MWK, Decimal):
  cash_price      – published cash selling price (merchant settlement basis)
  contract_total  – what the customer pays in total = cash_price x loan_multiplier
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
          deal_id=None, pricing_version=0, label="", procurement_cost=None) -> Quote:
    errors = []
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

    total = (cash * multiplier).quantize(CENT, rounding=ROUND_HALF_UP) if multiplier > 0 else Decimal("0.00")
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
        errors=tuple(errors),
    )


def quote_for_deal(deal, *, cash_price=None, term_months=None, overrides=None) -> Quote:
    """Quote a catalogue offer. `overrides` lets the HQ editor preview unsaved values."""
    values = {
        "cash_price": deal.selling_price if cash_price is None else cash_price,
        "loan_multiplier": deal.loan_multiplier,
        "deposit_percent": deal.deposit_percent,
        "term_months": term_months or deal.term_months,
        "frequency": deal.installment_frequency,
        "procurement_cost": deal.procurement_cost,
    }
    values.update({k: v for k, v in (overrides or {}).items() if k in values})
    return quote(
        deal_id=deal.pk, pricing_version=deal.pricing_version,
        label=deal.display_name + (f" · {deal.spec_label}" if deal.specs else ""),
        **values,
    )
