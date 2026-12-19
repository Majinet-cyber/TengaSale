"""
Portfolio intelligence from the Upya mirror.

Two kinds of number, never mixed up:

* UPYA figures are sums of fields Upya itself reports (totalCost, totalPaid,
  remainingDebt, payment amounts). They reconcile 1:1 with Upya.
* TENGA-DERIVED figures are explicit calculations on top of Upya data (rates,
  portfolio at risk, forecasts). Each carries a plain-language definition.

Forecasts are labelled as such and based only on each contract's own
minimum payment and remaining debt; nothing is extrapolated from invented
behaviour.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from decimal import Decimal

from django.db.models import Count, Q, Sum
from django.utils import timezone

from . import reporting
from .models import UpyaAsset, UpyaContract

ZERO = Decimal("0")
OPEN = ("ENABLED", "LOCKED")


@dataclass
class Metric:
    label: str
    value: object
    source: str  # "upya" or "derived"
    definition: str
    unit: str = "MWK"


@dataclass
class Portfolio:
    as_of: datetime
    metrics: dict = field(default_factory=dict)
    by_product: list = field(default_factory=list)
    by_duration: list = field(default_factory=list)
    attention: list = field(default_factory=list)
    limitations: list = field(default_factory=list)


def _sum(qs, field_name) -> Decimal:
    return qs.aggregate(t=Sum(field_name))["t"] or ZERO


def _local_day_start(now):
    local = timezone.localtime(now)
    return timezone.make_aware(datetime.combine(local.date(), time.min), timezone.get_current_timezone())


def collections_between(start, end) -> Decimal:
    return reporting.collected_between(start, end)["total"]


def expected_collections(days: int, now=None) -> Decimal:
    """Derived: if every open customer pays at least their minimum daily payment,
    capped at what they still owe. Not a promise; a ceiling for planning."""
    total = ZERO
    for c in reporting.contracts().filter(status__in=OPEN).only("min_payment", "frequency_days", "recurrent_payment", "remaining_debt"):
        daily = c.min_payment
        if not daily and c.recurrent_payment and c.frequency_days:
            daily = c.recurrent_payment / Decimal(c.frequency_days)
        if not daily or c.remaining_debt is None:
            continue
        total += min(daily * days, c.remaining_debt)
    return total.quantize(Decimal("1"))


def build_portfolio(now=None) -> Portfolio:
    now = now or timezone.now()
    today = _local_day_start(now)
    week = today - timedelta(days=timezone.localtime(now).weekday())
    month = today.replace(day=1)
    contracts = reporting.contracts()
    open_qs = contracts.filter(status__in=OPEN)
    locked_qs = contracts.filter(status="LOCKED")
    p = Portfolio(as_of=now)
    m = p.metrics

    counts = dict(contracts.values_list("status").annotate(n=Count("id")))
    m["active"] = Metric("Active contracts", counts.get("ENABLED", 0), "upya", "Contracts Upya reports as ENABLED (device usable).", "")
    m["locked"] = Metric("Locked", counts.get("LOCKED", 0), "upya", "Contracts Upya reports as LOCKED: access ended because payment is overdue.", "")
    m["completed"] = Metric("Paid off", counts.get("PAIDOFF", 0), "upya", "Contracts Upya reports as PAIDOFF.", "")
    m["written_off"] = Metric("Written off", counts.get("WRITEOFF", 0), "upya", "Contracts Upya reports as WRITEOFF.", "")

    m["portfolio_value"] = Metric("Contract value", _sum(contracts.exclude(status="CANCELLED"), "total_cost"), "upya",
                                  "Sum of Upya totalCost over all non-cancelled contracts: what customers agreed to pay in total.")
    m["collected_total"] = Metric("Paid on contracts", _sum(contracts.exclude(status="CANCELLED"), "total_paid"), "upya",
                                  "Sum of Upya totalPaid: money actually received, including deposits.")
    m["outstanding"] = Metric("Outstanding", _sum(open_qs, "remaining_debt"), "upya",
                              "Sum of Upya remainingDebt on ENABLED and LOCKED contracts: still owed, not yet received.")
    m["today"] = Metric("Collected today", collections_between(today, now + timedelta(seconds=1)), "upya",
                        "Confirmed Upya payments (ACCEPTED/ASSIGNED) dated today, Malawi time.")
    m["week"] = Metric("This week", collections_between(week, now + timedelta(seconds=1)), "upya",
                       "Confirmed Upya payments since Monday, Malawi time.")
    m["month"] = Metric("This month", collections_between(month, now + timedelta(seconds=1)), "upya",
                        "Confirmed Upya payments since the 1st of this month, Malawi time.")

    outstanding = m["outstanding"].value
    at_risk = _sum(locked_qs, "remaining_debt")
    m["par"] = Metric("Portfolio at risk", (at_risk * 100 / outstanding).quantize(Decimal("0.1")) if outstanding else ZERO, "derived",
                      "Share of outstanding debt sitting on LOCKED contracts (customers currently behind).", "%")

    cost_qs = contracts.exclude(status="CANCELLED").exclude(cost_of_goods__isnull=True)
    capital = _sum(cost_qs, "cost_of_goods")
    recovered = _sum(cost_qs, "total_paid")
    m["capital_deployed"] = Metric("Device cost financed", capital, "upya",
                                   "Sum of Upya loanSchedule.costOfGoods on contracts where Upya records it.")
    m["capital_recovered"] = Metric("Capital recovered", (min(recovered, capital) * 100 / capital).quantize(Decimal("0.1")) if capital else ZERO,
                                    "derived", "Collections on those contracts as a share of their device cost (capped at 100%).", "%")
    for days in (7, 30, 90):
        m[f"expected_{days}"] = Metric(f"Next {days} days", expected_collections(days, now), "derived",
                                       "Forecast ceiling: each open customer's minimum daily payment × days, capped at what they owe.")

    # Repayment performance by product and by duration (derived, explainable).
    def _group(key):
        rows = defaultdict(lambda: {"contracts": 0, "cost": ZERO, "paid": ZERO, "locked": 0})
        for c in contracts.exclude(status="CANCELLED").only("product_name", "duration", "total_cost", "total_paid", "status"):
            k = key(c) or "Unknown"
            r = rows[k]
            r["contracts"] += 1
            r["cost"] += c.total_cost or ZERO
            r["paid"] += c.total_paid or ZERO
            r["locked"] += 1 if c.status == "LOCKED" else 0
        out = []
        for k, r in rows.items():
            r["name"] = k
            r["collected_pct"] = (r["paid"] * 100 / r["cost"]).quantize(Decimal("0.1")) if r["cost"] else ZERO
            r["locked_pct"] = round(r["locked"] * 100 / r["contracts"]) if r["contracts"] else 0
            out.append(r)
        return sorted(out, key=lambda r: -r["contracts"])

    p.by_product = _group(lambda c: c.product_name)
    p.by_duration = _group(lambda c: f"{c.duration} months" if c.duration else "")

    # Who needs attention: locked customers first (most owed), then access ending within 48h.
    soon = now + timedelta(hours=48)
    attention = list(locked_qs.order_by("-remaining_debt")[:10])
    attention += list(contracts.filter(status="ENABLED", next_status_update__lte=soon).order_by("next_status_update")[:10])
    p.attention = attention[:15]

    cover = reporting.coverage()
    if not cover["all"]:
        p.limitations.append("No Upya data has been synchronised yet.")
    elif cover["waiting"]:
        p.limitations.append(f"{cover['waiting']} of {cover['all']} Upya contracts are not in these figures: nobody has marked them Real or Test.")
    if cover["unmatched_payments"]:
        p.limitations.append(f"{cover['unmatched_payments']} confirmed Upya payments have no contract, so they are not counted.")
    for d in reporting.differences():
        p.limitations.append(f"{d['contract'].contract_number}: Upya's total paid is MWK {d['upya_total']:,.0f}, but its confirmed payments add up to MWK {d['payments']:,.0f}.")
    if not capital:
        p.limitations.append("Upya has no device cost (costOfGoods) on these contracts, so capital recovery cannot be shown.")
    if not UpyaAsset.objects.exists():
        p.limitations.append("No device records synchronised from Upya yet.")
    return p


def reconcile_with_local() -> list[dict]:
    """Discrepancies between Tenga's local contracts and Upya (Upya wins; we only report)."""
    from portal.models import PaymentContract

    upya_by_key = {}
    for c in UpyaContract.objects.only("contract_number", "payg_number", "serial_number", "total_paid", "remaining_debt", "status"):
        for key in (c.contract_number, c.payg_number, c.serial_number):
            if key:
                upya_by_key[key.upper()] = c
    issues = []
    for local in PaymentContract.objects.exclude(status="cancelled").only(
        "contract_number", "payg_number", "imei_number", "provider_contract_reference", "amount_paid", "deposit_paid", "status"
    ):
        keys = [local.provider_contract_reference, local.payg_number, local.imei_number, local.contract_number]
        match = next((upya_by_key[k.upper()] for k in keys if k and k.upper() in upya_by_key), None)
        if match is None:
            issues.append({"local": local.contract_number, "upya": "", "issue": "Not found in Upya", "id": local.pk})
            continue
        local_paid = local.total_received
        if match.total_paid is not None and abs(local_paid - match.total_paid) >= Decimal("1"):
            issues.append({
                "local": local.contract_number, "upya": match.contract_number,
                "issue": f"Tenga shows MWK {local_paid:,.0f} paid; Upya shows MWK {match.total_paid:,.0f}",
            })
    return issues
