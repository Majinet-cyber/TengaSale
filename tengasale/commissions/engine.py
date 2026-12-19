"""Commission engine: which plan applies, what it pays, when, and why.

Everything is Decimal. Recording is idempotent: the ledger's unique key is
event + contract + beneficiary + plan code + rule position (+ milestone), so a
retried webhook, a re-saved contract or a newer plan version never pays twice.
Nothing here moves money: "paid" needs a payment reference entered by HQ.
"""
from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

from django.db import IntegrityError, transaction
from django.db.models import Q, Sum
from django.utils import timezone

from .plan_models import CommissionEntry, CommissionEntryChange, CommissionPlan, CommissionRule

logger = logging.getLogger(__name__)
CENT = Decimal("0.01")
ZERO = Decimal("0")


def money(value) -> Decimal:
    return Decimal(str(value or 0)).quantize(CENT, rounding=ROUND_HALF_UP)


def mwk(value) -> str:
    value = money(value)
    return f"MWK {value:,.0f}" if value == value.to_integral() else f"MWK {value:,.2f}"


# ── Facts about a contract ──────────────────────────────────────────────────

@dataclass
class Facts:
    selling_price: Decimal
    deposit: Decimal
    contract_value: Decimal
    collections: Decimal
    product: str
    contract: object = None

    @property
    def principal(self) -> Decimal:
        return max(self.selling_price - self.deposit, ZERO)

    @property
    def deposit_percent(self) -> Decimal:
        return (self.deposit / self.selling_price * 100) if self.selling_price else ZERO

    @property
    def paid_percent(self) -> Decimal:
        return (self.collections / self.contract_value * 100) if self.contract_value else ZERO

    def base(self, basis: str) -> Decimal:
        return {
            CommissionRule.BASIS_SELLING_PRICE: self.selling_price,
            CommissionRule.BASIS_PRINCIPAL: self.principal,
            CommissionRule.BASIS_CONTRACT_VALUE: self.contract_value,
            CommissionRule.BASIS_COLLECTIONS: self.collections,
        }.get(basis, ZERO)


def confirmed_collections(contract) -> Decimal:
    from portal.models import PaymentTransaction

    total = PaymentTransaction.objects.filter(
        payment_contract=contract, status=PaymentTransaction.STATUS_PAID).aggregate(t=Sum("amount"))["t"]
    return money(total)


def facts_for(contract) -> Facts:
    deposit = money(contract.deposit_paid or contract.deposit_required)
    return Facts(selling_price=money(contract.cash_price), deposit=deposit, contract_value=money(contract.total_amount),
                 collections=confirmed_collections(contract), product=contract.device_model or "", contract=contract)


def beneficiaries_for(contract) -> dict:
    app = contract.source_application
    people = {}
    if app is not None:
        if app.created_by_id:
            people[CommissionPlan.FOR_MERCHANT] = app.created_by
        from portal.services import resolve_underwriter_for_contract

        underwriter = resolve_underwriter_for_contract(contract)
        if underwriter is not None:
            people[CommissionPlan.FOR_UNDERWRITER] = underwriter
    return people


def terms_day(application, default=None) -> date:
    """The day whose plan governs a contract for its whole life: the day its application was approved."""
    at = getattr(application, "reviewed_at", None)
    return timezone.localtime(at).date() if at else (default or timezone.localdate())


def plan_covers_application(user, beneficiary_type: str, application) -> bool:
    """True when a published plan pays this person for this application, so the older scheme must not."""
    return user is not None and plan_for(user, beneficiary_type, terms_day(application)) is not None


def paid_by_older_scheme(contract, person) -> bool:
    from .models import Commission, CommissionLedger

    return (Commission.objects.filter(application_id=contract.source_application_id, user=person, amount__gt=0)
            .exclude(status=Commission.STATUS_CANCELLED).exists()
            or CommissionLedger.objects.filter(contract=contract, user=person, amount__gt=0).exists())


# ── Which plan applies ──────────────────────────────────────────────────────

def plan_for(user, beneficiary_type: str, day: date | None = None):
    """A person-specific published plan wins over the general one; the latest published wins within each."""
    day = day or timezone.localdate()
    # Retired versions still govern the days they were in force.
    base = CommissionPlan.objects.filter(beneficiary_type=beneficiary_type, published_at__isnull=False,
                                         effective_from__lte=day).filter(Q(effective_to__isnull=True) | Q(effective_to__gte=day))
    return (base.filter(beneficiary=user).order_by("-published_at").first()
            or base.filter(beneficiary__isnull=True).order_by("-published_at").first())


def plan_type_for_user(user):
    from accounts.utils import get_user_portal_role

    return {"merchant": CommissionPlan.FOR_MERCHANT, "underwriter": CommissionPlan.FOR_UNDERWRITER}.get(
        get_user_portal_role(user) or "")


def rule_applies(rule: CommissionRule, facts: Facts) -> bool:
    if rule.product_contains and rule.product_contains.lower() not in facts.product.lower():
        return False
    if rule.deposit_min_percent is not None and facts.deposit_percent < rule.deposit_min_percent:
        return False
    if rule.deposit_max_percent is not None and facts.deposit_percent > rule.deposit_max_percent:
        return False
    if rule.event == CommissionRule.EVENT_COLLECTION_MILESTONE and facts.paid_percent < (rule.milestone_percent or 0):
        return False
    return True


def calculate(rule: CommissionRule, facts: Facts) -> tuple[Decimal, Decimal]:
    if rule.method == CommissionRule.METHOD_FIXED:
        return ZERO, money(rule.fixed_amount)
    base = money(facts.base(rule.basis))
    return base, money(base * rule.percent / Decimal(100))


def terms_of(plan: CommissionPlan, rule: CommissionRule) -> dict:
    return {"plan": plan.name, "code": plan.code, "version": plan.version, "rule": describe_rule(rule),
            "method": rule.method, "fixed_amount": str(rule.fixed_amount), "percent": str(rule.percent),
            "basis": rule.basis, "vesting_days": rule.vesting_days,
            "payable_min_paid_percent": str(rule.payable_min_paid_percent or ""),
            "milestone_percent": str(rule.milestone_percent or "")}


# ── Recording events ────────────────────────────────────────────────────────

ACTIVE_STATUSES = {"active", "overdue", "locked", "completed"}


def is_activated(contract) -> bool:
    """Activated = a live contract whose deposit is confirmed in full (status alone is not enough)."""
    if contract.status not in ACTIVE_STATUSES:
        return False
    from portal.services import get_deposit_summary

    if money(contract.deposit_required) > 0:
        return get_deposit_summary(contract).can_activate_contract
    return confirmed_collections(contract) > 0  # no deposit due: the first confirmed payment proves it is live


def record_event(contract, event: str, at=None) -> list:
    """Create the ledger entries an event earns. Safe to call any number of times."""
    if not CommissionPlan.objects.filter(published_at__isnull=False).exists() or not is_activated(contract):
        return []
    at = at or timezone.now()
    day = timezone.localtime(at).date() if timezone.is_aware(at) else at.date()
    facts = facts_for(contract)
    created = []
    for btype, person in beneficiaries_for(contract).items():
        plan = plan_for(person, btype, terms_day(contract.source_application, day))
        if plan is None or paid_by_older_scheme(contract, person):
            continue
        for rule in plan.rules.filter(event=event):
            if not rule_applies(rule, facts):
                continue
            base, amount = calculate(rule, facts)
            if amount <= 0:
                continue
            key = f"{event}:{contract.pk}:{person.pk}:{plan.code}:{rule.order}"
            if event == CommissionRule.EVENT_COLLECTION_MILESTONE:
                key += f":{rule.milestone_percent}"
            try:
                with transaction.atomic():
                    entry, made = CommissionEntry.objects.get_or_create(idempotency_key=key, defaults=dict(
                        beneficiary=person, plan=plan, rule=rule, plan_version=plan.version, contract=contract,
                        event=event, base_amount=base, basis=rule.basis if rule.method == rule.METHOD_PERCENT else "",
                        amount=amount, terms=terms_of(plan, rule), event_at=at,
                        earned_on=day + timedelta(days=rule.vesting_days),
                        payable_min_paid_percent=rule.payable_min_paid_percent,
                        explanation=f"{dict(CommissionRule.EVENT_CHOICES)[event]} · {contract.contract_number}"))
            except IntegrityError:
                continue  # a parallel call recorded it first
            if made:
                created.append(entry)
    if created:
        refresh_statuses(CommissionEntry.objects.filter(pk__in=[e.pk for e in created]))
    return created


ALLOWED = {
    CommissionEntry.STATUS_PENDING: {CommissionEntry.STATUS_EARNED, CommissionEntry.STATUS_ON_HOLD, CommissionEntry.STATUS_REVERSED},
    CommissionEntry.STATUS_EARNED: {CommissionEntry.STATUS_PAYABLE, CommissionEntry.STATUS_ON_HOLD, CommissionEntry.STATUS_REVERSED},
    CommissionEntry.STATUS_PAYABLE: {CommissionEntry.STATUS_PAID, CommissionEntry.STATUS_ON_HOLD, CommissionEntry.STATUS_REVERSED},
    CommissionEntry.STATUS_ON_HOLD: {CommissionEntry.STATUS_PENDING, CommissionEntry.STATUS_REVERSED},
    CommissionEntry.STATUS_PAID: set(),
    CommissionEntry.STATUS_REVERSED: set(),
}


def set_status(entry, to: str, by=None, reason: str = "", reference: str = ""):
    if to not in ALLOWED.get(entry.status, set()):
        raise ValueError(f"Cannot move from {entry.get_status_display()} to {dict(CommissionEntry.STATUS_CHOICES)[to]}.")
    if to == CommissionEntry.STATUS_PAID and not reference.strip():
        raise ValueError("Enter the payment reference before marking it paid.")
    if to in (CommissionEntry.STATUS_ON_HOLD, CommissionEntry.STATUS_REVERSED) and not reason.strip():
        raise ValueError("Write a reason.")
    with transaction.atomic():
        current = CommissionEntry.objects.select_for_update().get(pk=entry.pk).status
        if current != entry.status:
            raise ValueError("This entry was just changed by someone else. Reload and try again.")
        CommissionEntryChange.objects.create(entry=entry, from_status=entry.status, to_status=to, reason=reason[:255],
                                             reference=reference[:120], changed_by=by)
        entry.status = to
        fields = ["status"]
        if to == CommissionEntry.STATUS_PAID:
            entry.paid_at, entry.payment_reference = timezone.now(), reference.strip()[:120]
            fields += ["paid_at", "payment_reference"]
        entry.save(update_fields=fields)
    return entry


def refresh_statuses(qs=None, today=None):
    """Pending → earned once vested; earned → payable once the payment requirement is met."""
    today = today or timezone.localdate()
    qs = qs if qs is not None else CommissionEntry.objects.all()
    moved = 0
    for entry in qs.filter(kind=CommissionEntry.KIND_EARNING, status=CommissionEntry.STATUS_PENDING, earned_on__lte=today):
        set_status(entry, CommissionEntry.STATUS_EARNED, reason="Waiting period over")
        moved += 1
    for entry in qs.filter(kind=CommissionEntry.KIND_EARNING, status=CommissionEntry.STATUS_EARNED).select_related("contract"):
        need = entry.payable_min_paid_percent
        if need is None or (entry.contract and facts_for(entry.contract).paid_percent >= need):
            set_status(entry, CommissionEntry.STATUS_PAYABLE,
                       reason="Payment requirement met" if need is not None else "No payment requirement")
            moved += 1
    return moved


def refresh_once_a_day():
    """Waiting periods end with time, not with an event. There is no scheduler, so the first HQ visit each day does it."""
    from django.core.cache import cache

    if cache.add(f"commission-refresh:{timezone.localdate()}", 1, 60 * 60 * 24):
        refresh_statuses()


def hold_if_not_activated(contract) -> int:
    """A reversed deposit means the contract is no longer proven live: hold what is unpaid until HQ decides."""
    if is_activated(contract):
        return 0
    held = 0
    for entry in CommissionEntry.objects.filter(contract=contract, kind=CommissionEntry.KIND_EARNING, status__in=[
            CommissionEntry.STATUS_PENDING, CommissionEntry.STATUS_EARNED, CommissionEntry.STATUS_PAYABLE]):
        set_status(entry, CommissionEntry.STATUS_ON_HOLD, reason="A payment on this contract was reversed")
        held += 1
    return held


def adjust(beneficiary, amount, reason: str, by, reference: str = "", adjusts=None, contract=None):
    """A correction is a new signed entry; the original stays exactly as it was."""
    if not (reason or "").strip():
        raise ValueError("Write a reason for the adjustment.")
    amount = money(amount)
    if amount == 0:
        raise ValueError("Adjustment amount cannot be zero.")
    return CommissionEntry.objects.create(
        beneficiary=beneficiary, kind=CommissionEntry.KIND_ADJUSTMENT, idempotency_key=f"adjustment:{uuid.uuid4()}",
        amount=amount, contract=contract or (adjusts.contract if adjusts else None), adjusts=adjusts,
        plan=adjusts.plan if adjusts else None, plan_version=adjusts.plan_version if adjusts else 0,
        terms={"previous_amount": str(adjusts.amount) if adjusts else "", "new_amount": str(adjusts.amount + amount) if adjusts else ""},
        status=CommissionEntry.STATUS_PAYABLE, reason=reason.strip(), supporting_reference=reference[:120],
        explanation="Adjustment by HQ", created_by=by)


def reverse(entry, reason: str, by, reference: str = ""):
    """Undo an earning. Unpaid: it is marked reversed. Already paid: a negative entry is deducted from the next payout."""
    if (entry.kind != CommissionEntry.KIND_EARNING or entry.status == CommissionEntry.STATUS_REVERSED
            or entry.corrections.filter(kind=CommissionEntry.KIND_REVERSAL).exists()):
        raise ValueError("Only an earning that is not already reversed can be reversed.")
    if not (reason or "").strip():
        raise ValueError("Write a reason for the reversal.")
    with transaction.atomic():
        paid = entry.status == CommissionEntry.STATUS_PAID
        reversal = CommissionEntry.objects.create(
            beneficiary=entry.beneficiary, kind=CommissionEntry.KIND_REVERSAL, idempotency_key=f"reversal:{entry.pk}",
            amount=-entry.amount, contract=entry.contract, adjusts=entry, plan=entry.plan, plan_version=entry.plan_version,
            terms={"reverses": entry.pk, "previous_amount": str(entry.amount), "new_amount": "0"},
            status=CommissionEntry.STATUS_PAYABLE if paid else CommissionEntry.STATUS_REVERSED,
            reason=reason.strip(), supporting_reference=reference[:120],
            explanation="Deducted from your next payout" if paid else "Reversed before payment", created_by=by)
        if not paid:
            set_status(entry, CommissionEntry.STATUS_REVERSED, by=by, reason=reason, reference=reference)
    return reversal


# ── Plans: publish, new version, preview, words ─────────────────────────────

def publish(plan: CommissionPlan, by):
    if plan.status != CommissionPlan.STATUS_DRAFT:
        raise ValueError("Only a draft can be published.")
    rules = list(plan.rules.all())
    if not rules:
        raise ValueError("Add at least one rule before publishing.")
    if plan.effective_from < timezone.localdate():
        raise ValueError("The start date is in the past. Choose today or later: plans never change past earnings.")
    for rule in rules:
        rule.full_clean(exclude=["plan"])
    with transaction.atomic():
        for old in CommissionPlan.objects.filter(code=plan.code, status=CommissionPlan.STATUS_PUBLISHED).exclude(pk=plan.pk):
            old.status = CommissionPlan.STATUS_RETIRED
            if old.effective_to is None or old.effective_to >= plan.effective_from:
                old.effective_to = plan.effective_from - timedelta(days=1)
            old.save(update_fields=["status", "effective_to"])
        plan.status, plan.published_by, plan.published_at = CommissionPlan.STATUS_PUBLISHED, by, timezone.now()
        plan.save(update_fields=["status", "published_by", "published_at"])
    return plan


def new_version(plan: CommissionPlan, by) -> CommissionPlan:
    """Copy a plan into an editable draft with the next version number."""
    latest = CommissionPlan.objects.filter(code=plan.code).order_by("-version").first()
    rules = list(plan.rules.all())
    draft = CommissionPlan.objects.create(
        code=plan.code, version=latest.version + 1, name=plan.name, beneficiary_type=plan.beneficiary_type,
        beneficiary=plan.beneficiary, effective_from=max(timezone.localdate(), plan.effective_from),
        payout_schedule=plan.payout_schedule, payout_day=plan.payout_day, notes=plan.notes, created_by=by)
    for rule in rules:
        rule.pk, rule.plan = None, draft
        rule.save()
    return draft


def preview(plan: CommissionPlan, selling_price, deposit, contract_value, product="", collections=0, day=None) -> list:
    """What a beneficiary would earn under this plan for one contract, and when."""
    day = day or timezone.localdate()
    facts = Facts(money(selling_price), money(deposit), money(contract_value), money(collections), product or "")
    lines = []
    for rule in plan.rules.all():
        f = facts
        if rule.event == CommissionRule.EVENT_COLLECTION_MILESTONE:  # preview it at the moment the milestone is reached
            f = Facts(facts.selling_price, facts.deposit, facts.contract_value,
                      money(facts.contract_value * (rule.milestone_percent or 0) / 100), facts.product)
        applies = rule_applies(rule, f)
        base, amount = calculate(rule, f) if applies else (ZERO, ZERO)
        lines.append({"rule": describe_rule(rule), "applies": applies, "base": base, "amount": amount,
                      "earned_on": day + timedelta(days=rule.vesting_days) if applies else None,
                      "payable_when": payable_words(rule)})
    return lines


def describe_rule(rule: CommissionRule) -> str:
    if rule.method == CommissionRule.METHOD_FIXED:
        what = f"{mwk(rule.fixed_amount)}"
    else:
        what = f"{rule.percent.normalize():f}% of the {dict(CommissionRule.BASIS_CHOICES).get(rule.basis, '').lower()}"
    when = {
        CommissionRule.EVENT_ACTIVATION: "for every contract activated (deposit confirmed)",
        CommissionRule.EVENT_COLLECTION_MILESTONE: f"when a customer has paid {rule.milestone_percent.normalize() if rule.milestone_percent else 0:f}% of the contract value",
        CommissionRule.EVENT_QA_PASSED: "for every application that passes quality review",
        CommissionRule.EVENT_APPROVAL: "for every application approved",
    }[rule.event]
    limits = []
    if rule.product_contains:
        limits.append(f"only for {rule.product_contains}")
    if rule.deposit_min_percent is not None or rule.deposit_max_percent is not None:
        lo = f"{rule.deposit_min_percent.normalize():f}%" if rule.deposit_min_percent is not None else "any"
        hi = f"{rule.deposit_max_percent.normalize():f}%" if rule.deposit_max_percent is not None else "any"
        limits.append(f"deposit between {lo} and {hi}")
    return f"{what} {when}" + (f" ({'; '.join(limits)})" if limits else "") + "."


def payable_words(rule: CommissionRule) -> str:
    parts = []
    if rule.vesting_days:
        parts.append(f"{rule.vesting_days} days after it is earned")
    if rule.payable_min_paid_percent:
        parts.append(f"once the customer has paid {rule.payable_min_paid_percent.normalize():f}% of the contract")
    return ("Payable " + " and ".join(parts) + ".") if parts else "Payable straight away."


def explain(entry: CommissionEntry) -> str:
    if entry.kind == CommissionEntry.KIND_ADJUSTMENT:
        return f"HQ adjustment: {entry.reason}"
    if entry.kind == CommissionEntry.KIND_REVERSAL:
        return f"Reversal: {entry.reason}. {entry.explanation}."
    s = entry.status
    if s == CommissionEntry.STATUS_PENDING:
        return f"Earned on {entry.earned_on:%d %b %Y} if nothing changes (waiting period under your plan)."
    if s == CommissionEntry.STATUS_EARNED:
        need = entry.payable_min_paid_percent
        paid = facts_for(entry.contract).paid_percent if entry.contract else ZERO
        return f"Earned. Becomes payable when the customer has paid {need.normalize():f}% (now {paid:.0f}%)." if need else "Earned."
    if s == CommissionEntry.STATUS_PAYABLE:
        return "Payable. It will be included in the next payout."
    if s == CommissionEntry.STATUS_PAID:
        return f"Paid on {timezone.localtime(entry.paid_at):%d %b %Y}, reference {entry.payment_reference}."
    if s == CommissionEntry.STATUS_ON_HOLD:
        last = entry.changes.filter(to_status=CommissionEntry.STATUS_ON_HOLD).last()
        return f"On hold: {last.reason if last else 'HQ is reviewing it'}."
    last = entry.changes.filter(to_status=CommissionEntry.STATUS_REVERSED).last()
    return f"Reversed: {last.reason if last else entry.reason}."


def summary(user) -> dict:
    rows = CommissionEntry.objects.filter(beneficiary=user)
    totals = {s: money(rows.filter(status=s).aggregate(t=Sum("amount"))["t"]) for s, _ in CommissionEntry.STATUS_CHOICES}
    return totals


def next_payout_date(plan: CommissionPlan, today=None):
    today = today or timezone.localdate()
    if plan is None or plan.payout_schedule == CommissionPlan.SCHEDULE_MANUAL:
        return None
    if plan.payout_schedule == CommissionPlan.SCHEDULE_WEEKLY:
        target = (min(max(plan.payout_day, 1), 7) - 1)
        return today + timedelta(days=(target - today.weekday()) % 7)
    import calendar

    day = min(plan.payout_day or 25, calendar.monthrange(today.year, today.month)[1])
    candidate = today.replace(day=day)
    if candidate < today:
        year, month = (today.year + 1, 1) if today.month == 12 else (today.year, today.month + 1)
        candidate = date(year, month, min(plan.payout_day or 25, calendar.monthrange(year, month)[1]))
    return candidate
