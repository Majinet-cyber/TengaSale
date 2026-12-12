"""HQ pricing writes: validation, optimistic concurrency, audit.

Only HQ calls these (views are @hq_required). Merchants and underwriters have no code
path that writes a DeviceDeal price; their forms can only *select* an offer, and the
server re-derives the price via DeviceDeal.allowed_cash_price + deals.quote.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from core.commercial import ALLOWED_CONTRACT_TERMS

from .device_media import photo_by_key
from .models import DealPriceChange, DeviceDeal
from .quote import plan_options, quote_for_deal, term_plan_problems

TERM_FIELDS = tuple(f"term_{kind}_{t}" for t in ALLOWED_CONTRACT_TERMS for kind in ("enabled", "discount"))

# Fields that define the customer offer; every change is versioned and audited.
PRICED_FIELDS = (
    "cash_price", "default_cash_price", "min_cash_price", "max_cash_price", "procurement_cost",
    "deposit_percent", "loan_multiplier", "term_months", "installment_frequency", "term_discounts",
)
TRACKED_FIELDS = PRICED_FIELDS + (
    "publication_status", "is_active", "stock_status", "photo_key", "model_name", "specs", "condition", "is_featured",
)


def deposit_bounds():
    from .models import deposit_policy_bounds

    return deposit_policy_bounds()


class PriceConflict(Exception):
    def __init__(self, current: DeviceDeal):
        super().__init__("This offer was changed by someone else.")
        self.current = current


@dataclass
class PriceForm:
    """Plain parsed form so invalid input is retained exactly as typed."""

    raw: dict
    values: dict = field(default_factory=dict)
    errors: dict = field(default_factory=dict)

    @property
    def is_valid(self):
        return not self.errors


def _dec(raw, name, errors, *, required=True, label=None):
    text = str(raw.get(name, "") or "").replace(",", "").replace("MWK", "").strip()
    if not text:
        if required:
            errors[name] = f"Enter the {label or name.replace('_', ' ')}."
        return None
    try:
        value = Decimal(text)
    except InvalidOperation:
        errors[name] = "Enter a number."
        return None
    if value < 0:
        errors[name] = "Must not be negative."
        return None
    return value.quantize(Decimal("0.01"))


def parse_price_form(post, deal: DeviceDeal) -> PriceForm:
    form = PriceForm(raw={k: post.get(k, "") for k in post.keys()})
    raw, errors, v = form.raw, form.errors, form.values
    v["cash_price"] = _dec(raw, "cash_price", errors, label="cash selling price")
    if v["cash_price"] is not None and v["cash_price"] <= 0:
        errors["cash_price"] = "Cash price must be above zero."
    v["deposit_percent"] = _dec(raw, "deposit_percent", errors, label="deposit percentage")
    low, high = deposit_bounds()
    if v["deposit_percent"] is not None and not low <= v["deposit_percent"] <= high:
        errors["deposit_percent"] = f"Deposit policy allows {low:g}% to {high:g}%."
    v["loan_multiplier"] = _dec(raw, "loan_multiplier", errors, label="total-to-cash multiplier")
    if v["loan_multiplier"] is not None and not Decimal("1") <= v["loan_multiplier"] <= Decimal("5"):
        errors["loan_multiplier"] = "Use a multiplier between 1.00 and 5.00."
    if raw.get("plans_form"):
        # Plan editor: each enabled length with its discount off the 12-month total.
        discounts = {}
        for t in ALLOWED_CONTRACT_TERMS:
            if raw.get(f"term_enabled_{t}") not in ("on", "true", "1"):
                continue
            if t == 12:
                discounts["12"] = "0"
                continue
            pct = _dec(raw, f"term_discount_{t}", errors, label=f"{t}-month discount")
            if pct is not None and not Decimal("0") < pct < Decimal("100"):
                errors[f"term_discount_{t}"] = "Use a discount above 0% and below 100%."
            elif pct is not None:
                discounts[str(t)] = f"{pct.normalize():f}"
        if not discounts:
            errors["terms"] = "Offer at least one plan length."
        v["term_discounts"] = discounts
        v["term_months"] = max((int(t) for t in discounts), default=12)
        if not errors and v.get("cash_price") and v.get("loan_multiplier"):
            problems = term_plan_problems(v["cash_price"], v["loan_multiplier"], discounts)
            if problems:
                errors["terms"] = " ".join(problems)
    else:
        try:
            v["term_months"] = int(raw.get("term_months") or 0)
        except ValueError:
            v["term_months"] = 0
        if v["term_months"] not in ALLOWED_CONTRACT_TERMS:
            errors["term_months"] = "Choose 3, 6 or 12 months."
        v["term_discounts"] = dict(deal.term_discounts or {})
    v["installment_frequency"] = raw.get("installment_frequency") or deal.installment_frequency
    if v["installment_frequency"] not in dict(DeviceDeal.FREQUENCY_CHOICES):
        errors["installment_frequency"] = "Choose a billing frequency."
    # Advanced (optional)
    v["procurement_cost"] = _dec(raw, "procurement_cost", errors, required=False)
    v["min_cash_price"] = _dec(raw, "min_cash_price", errors, required=False) or Decimal("0")
    v["max_cash_price"] = _dec(raw, "max_cash_price", errors, required=False) or Decimal("0")
    if (v["min_cash_price"] or v["max_cash_price"]) and v["cash_price"]:
        if not (v["min_cash_price"] and v["max_cash_price"]):
            errors["max_cash_price"] = "Set both ends of the range, or leave both empty for a fixed price."
        elif not v["min_cash_price"] <= v["cash_price"] <= v["max_cash_price"]:
            errors["max_cash_price"] = "The cash price must sit inside the merchant range."
    v["stock_status"] = raw.get("stock_status") or deal.stock_status
    if v["stock_status"] not in dict(DeviceDeal.STOCK_CHOICES):
        errors["stock_status"] = "Choose a stock status."
    key = (raw.get("photo_key") or "").strip()
    if key and not photo_by_key(key):
        errors["photo_key"] = "Choose a verified photo."
    v["photo_key"] = key
    v["model_name"] = (raw.get("model_name") or deal.model_name or "").strip()[:120]
    if not v["model_name"]:
        errors["model_name"] = "Enter the model name."
    v["specs"] = (raw.get("specs") or deal.specs or "").strip()[:80]
    v["condition"] = raw.get("condition") or deal.condition
    if v["condition"] not in dict(DeviceDeal.CONDITION_CHOICES):
        errors["condition"] = "Choose a condition."
    v["is_featured"] = raw.get("is_featured") in ("on", "true", "1")
    try:
        v["expected_version"] = int(raw.get("pricing_version") or 0)
    except ValueError:
        v["expected_version"] = 0
    return form


def _snapshot(deal):
    out = {}
    for name in TRACKED_FIELDS:
        value = getattr(deal, name)
        out[name] = str(value) if isinstance(value, Decimal) else value
    return out


def _overrides(form: PriceForm):
    v = form.values
    overrides = {
        k: v.get(k) for k in ("cash_price", "loan_multiplier", "deposit_percent", "term_months", "installment_frequency", "procurement_cost")
        if v.get(k) not in (None, "")
    }
    if "installment_frequency" in overrides:
        overrides["frequency"] = overrides.pop("installment_frequency")
    if "term_discounts" in v:
        overrides["term_discounts"] = v["term_discounts"]
    return overrides


def preview_quote(deal, form: PriceForm):
    return quote_for_deal(deal, overrides=_overrides(form))


def preview_plans(deal, form: PriceForm | None):
    """Every offered plan as the customer would see it, before publication."""
    if form is None:
        return plan_options(deal)
    return plan_options(deal, overrides=_overrides(form))


@transaction.atomic
def save_pricing(deal_id: int, form: PriceForm, *, user, publish_action: str = "keep") -> tuple[DeviceDeal, DealPriceChange | None]:
    """Apply a validated form. publish_action: keep | publish | unpublish | retire.

    Raises PriceConflict if the offer changed since the editor loaded it, unless the
    stored values already equal the submitted ones (a repeated submit)."""
    deal = DeviceDeal.objects.select_for_update().select_related("brand").get(pk=deal_id)
    v = form.values
    before = _snapshot(deal)

    def apply(target):
        target.cash_price = v["cash_price"]
        target.default_cash_price = v["cash_price"]
        target.min_cash_price = v["min_cash_price"]
        target.max_cash_price = v["max_cash_price"]
        target.procurement_cost = v["procurement_cost"]
        target.deposit_percent = v["deposit_percent"]
        target.loan_multiplier = v["loan_multiplier"]
        target.term_months = v["term_months"]
        target.term_discounts = v["term_discounts"]
        target.installment_frequency = v["installment_frequency"]
        target.stock_status = v["stock_status"]
        target.photo_key = v["photo_key"]
        target.model_name = v["model_name"]
        target.specs = v["specs"]
        target.condition = v["condition"]
        target.is_featured = v["is_featured"]

    apply(deal)
    if publish_action == "publish":
        blockers = deal.publication_blockers()
        if blockers:
            raise ValueError("Cannot publish yet: " + " ".join(blockers))
        deal.publication_status = DeviceDeal.STATUS_PUBLISHED
        deal.is_active = True
    elif publish_action == "unpublish":
        deal.publication_status = DeviceDeal.STATUS_DRAFT
    elif publish_action == "retire":
        deal.publication_status = DeviceDeal.STATUS_RETIRED
    after = _snapshot(deal)
    changed = before != after

    if v["expected_version"] != deal.pricing_version:
        if not changed:
            return deal, None  # double submit of an already-saved change
        deal.refresh_from_db()
        raise PriceConflict(deal)
    if not changed:
        return deal, None

    deal.full_clean()
    now = timezone.now()
    priced_changed = any(before[k] != after[k] for k in PRICED_FIELDS)
    from_version = deal.pricing_version
    if priced_changed:
        deal.pricing_version = from_version + 1
        deal.price_effective_at = now
    if deal.publication_status == DeviceDeal.STATUS_PUBLISHED and before["publication_status"] != DeviceDeal.STATUS_PUBLISHED:
        deal.published_at = now
    deal.updated_by = user
    if publish_action == "publish":
        # Publishing applies the submitted values; any pending draft is now spent.
        deal.pending_changes = {}
        deal.pending_base_version = deal.pending_saved_at = deal.pending_saved_by = None
    deal.save()
    change = DealPriceChange.objects.create(
        deal=deal, changed_by=user, effective_at=now, from_version=from_version, to_version=deal.pricing_version,
        previous=before, new=after, publication_status=deal.publication_status,
        note={"publish": "Published", "unpublish": "Moved to draft", "retire": "Retired"}.get(publish_action, ""),
    )
    from core.models import AuditLog
    AuditLog.objects.create(
        user=user, action="hq_offer_price_change", object_type="DeviceDeal", object_id=str(deal.pk),
        detail={"from_version": from_version, "to_version": deal.pricing_version, "fields": change.changed_fields(),
                "publication_status": deal.publication_status},
    )
    return deal, change


PENDING_FIELDS = (
    "cash_price", "deposit_percent", "loan_multiplier", "term_months", "installment_frequency", "procurement_cost",
    "min_cash_price", "max_cash_price", "stock_status", "photo_key", "model_name", "specs", "condition", "is_featured",
    "plans_form", *TERM_FIELDS,
)


@transaction.atomic
def save_pending_draft(deal_id: int, form: PriceForm, *, user) -> DeviceDeal:
    """Keep edits to a live offer as a draft. The published terms, version and every
    quote stay exactly as they are until HQ chooses Save & publish."""
    deal = DeviceDeal.objects.select_for_update().select_related("brand").get(pk=deal_id)
    if form.values["expected_version"] != deal.pricing_version:
        raise PriceConflict(deal)
    pending = {k: str(form.raw.get(k, "") or "") for k in PENDING_FIELDS}
    if deal.pending_changes == pending:
        return deal
    deal.pending_changes = pending
    deal.pending_base_version = deal.pricing_version
    deal.pending_saved_at = timezone.now()
    deal.pending_saved_by = user
    deal.save(update_fields=["pending_changes", "pending_base_version", "pending_saved_at", "pending_saved_by", "updated_at"])
    from core.models import AuditLog
    AuditLog.objects.create(user=user, action="hq_offer_draft_saved", object_type="DeviceDeal", object_id=str(deal.pk),
                            detail={"base_version": deal.pricing_version, "fields": sorted(k for k, v in pending.items() if v)})
    return deal


@transaction.atomic
def discard_pending_draft(deal_id: int, *, user) -> DeviceDeal:
    deal = DeviceDeal.objects.select_for_update().get(pk=deal_id)
    if deal.pending_changes:
        deal.pending_changes = {}
        deal.pending_base_version = deal.pending_saved_at = deal.pending_saved_by = None
        deal.save(update_fields=["pending_changes", "pending_base_version", "pending_saved_at", "pending_saved_by", "updated_at"])
        from core.models import AuditLog
        AuditLog.objects.create(user=user, action="hq_offer_draft_discarded", object_type="DeviceDeal", object_id=str(deal.pk), detail={})
    return deal


def create_draft(*, brand, model_name, specs, user) -> DeviceDeal:
    deal = DeviceDeal.objects.create(
        brand=brand, model_name=model_name.strip()[:120], specs=specs.strip()[:80],
        publication_status=DeviceDeal.STATUS_DRAFT, is_active=True,
        cash_price=0, default_cash_price=0, created_by=user, updated_by=user, catalog_source="hq",
    )
    from core.models import AuditLog
    AuditLog.objects.create(user=user, action="hq_offer_draft_created", object_type="DeviceDeal",
                            object_id=str(deal.pk), detail={"model": deal.model_name, "brand": brand.name})
    return deal
