"""Automated credit assessment.

Every submission is routed by a fixed bucket, so the slider decides how many
applications are ASSESSED automatically and never how many are approved.

* Manual: nothing is assessed.
* Shadow: routed applications are assessed and recorded. An underwriter still
  decides every one, and is not shown the result, so the two can be compared.
* Live: an application that passes every check is approved. Anything else goes
  to a person. Nothing is ever declined automatically.
"""
from __future__ import annotations

import hashlib
import logging
from decimal import Decimal

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Sum
from django.utils import timezone

from .credit_models import AutomatedAssessment, AutomationChange, AutomationControl, CreditPolicy

logger = logging.getLogger(__name__)
ZERO = Decimal("0")
OPEN_CONTRACTS = ("pending_activation", "active", "overdue", "locked")
MIN_COMPARABLE = 30  # fewer decisions than this are shown but not compared


def live_allowed() -> bool:
    """Set on the server only after the owner and the legal review authorise it."""
    return bool(getattr(settings, "CREDIT_AUTOMATION_LIVE_ALLOWED", False))


def current_policy() -> CreditPolicy | None:
    return CreditPolicy.objects.filter(status=CreditPolicy.PUBLISHED).order_by("-version").first()


def bucket_for(application) -> int:
    digest = hashlib.sha256(f"tenga-route:{application.application_number}".encode()).hexdigest()
    return int(digest[:8], 16) % 100


def live_blockers(control: AutomationControl | None = None) -> list[str]:
    control = control or AutomationControl.current()
    out = []
    if not live_allowed():
        out.append("Live approval has not been authorised on the server (CREDIT_AUTOMATION_LIVE_ALLOWED).")
    policy = current_policy()
    if policy is None:
        out.append("No credit policy is published.")
    elif policy.missing():
        out.append("The published policy is incomplete: " + ", ".join(policy.missing()) + ".")
    unset = [str(control._meta.get_field(f).verbose_name) for f in control.LIMITS if getattr(control, f) is None]
    if unset:
        out.append("Risk limits not set: " + ", ".join(unset) + ".")
    return out


# ── the checks ──────────────────────────────────────────────────────────────

def _customer_contracts(application):
    from django.db.models import Q

    from portal.models import PaymentContract

    match = Q(pk__in=[])
    if (application.national_id or "").strip():
        match |= Q(customer_national_id__iexact=application.national_id.strip())
    if (application.customer_phone or "").strip():
        match |= Q(customer_phone__endswith=application.customer_phone.strip())
    return PaymentContract.objects.filter(match).exclude(source_application=application)


def assess(application, policy: CreditPolicy) -> list[dict]:
    """Every check with its answer. Details carry ratios and limits, never personal data."""
    from core.commercial import validate_application_pricing

    from .services import _can_approve_application_risk, find_existing_customer_exposure

    checks: list[dict] = []

    def add(key, label, passed, detail):
        checks.append({"key": key, "label": label, "passed": bool(passed), "detail": detail})

    def limit(key, label, value, bound, ok, words):
        if bound is None:
            add(key, label, False, "HQ has not set this limit.")
        elif value is None:
            add(key, label, False, "The figure needed is missing.")
        else:
            add(key, label, ok(value, bound), words(value, bound))

    add("identity", "Identity verified", application.kyc_status == "approved",
        "Verified." if application.kyc_status == "approved" else "Identity verification is not approved.")

    evidence = {"face photo": application.customer_face_image, "ID front": application.id_front_image,
                "ID back": application.id_back_image, "name": application.customer_name,
                "National ID": application.national_id, "phone number": application.customer_phone,
                "agreement to terms": application.agreed_to_terms}
    absent = [k for k, v in evidence.items() if not v]
    add("evidence", "Required evidence", not absent, "Complete." if not absent else "Missing: " + ", ".join(absent) + ".")

    income = application.exact_monthly_income or ZERO
    review = getattr(application, "underwriter_review", None)
    confirmed = bool(review and review.income_confirmed)
    if policy.income_basis == CreditPolicy.INCOME_VERIFIED:
        add("income", "Income confirmed", income > 0 and confirmed,
            "Confirmed by a person." if income > 0 and confirmed else "Nobody has confirmed the customer's income.")
    else:
        add("income", "Income declared", income > 0, "Declared by the customer." if income > 0 else "No income declared.")

    open_contracts = [c for c in _customer_contracts(application) if c.status in OPEN_CONTRACTS]
    existing_monthly = sum((Decimal(c.daily_price or 0) * 30 for c in open_contracts), ZERO)
    monthly = application.calculated_monthly_payment or ZERO
    share = ((monthly + existing_monthly) * 100 / income).quantize(Decimal("0.1")) if income > 0 and monthly > 0 else None
    limit("affordability", "Affordability", share, policy.max_repayment_percent, lambda v, b: v <= b,
          lambda v, b: f"Repayments take {v}% of income, limit {b.normalize():f}%.")

    limit("deposit", "Deposit", Decimal(application.selected_deposit_percent or 0), policy.min_deposit_percent, lambda v, b: v >= b,
          lambda v, b: f"Deposit {v.normalize():f}%, minimum {b.normalize():f}%.")

    total = application.calculated_total_loan or ZERO
    limit("amount", "Contract amount", total if total > 0 else None, policy.max_contract_value, lambda v, b: v <= b,
          lambda v, b: f"MWK {v:,.0f}, limit MWK {b:,.0f}.")

    exposure = sum((Decimal(c.remaining_amount or 0) for c in open_contracts), ZERO) + total
    limit("exposure", "Total owed by this customer", exposure if total > 0 else None, policy.max_customer_exposure,
          lambda v, b: v <= b, lambda v, b: f"MWK {v:,.0f} including this contract, limit MWK {b:,.0f}.")

    worst = max((c.analytics_days_late or 0 for c in _customer_contracts(application)), default=0)
    limit("history", "Tenga repayment history", worst, policy.max_days_late, lambda v, b: v <= b,
          lambda v, b: f"At most {v} days late now, limit {b}.")

    deal = application.deal
    eligible = bool(deal and deal.is_active and policy.eligible_brands.filter(pk=deal.brand_id).exists())
    add("product", "Phone qualifies", eligible, "Qualifies." if eligible else "This phone is not in the policy or is off sale.")

    priced, missing = validate_application_pricing(application)
    add("pricing", "Price and term", priced, "Complete." if priced else "Missing: " + ", ".join(missing) + ".")

    found = find_existing_customer_exposure(application.national_id, application.customer_phone, application.pk)
    reviewed = _can_approve_application_risk(application)
    clear = found["risk_level"] in ("none", "low") and reviewed["can_approve"]
    add("fraud", "Duplicate and fraud checks", clear,
        "Nothing found." if clear else "Matches an earlier customer record. A person must look.")
    return checks


# ── routing and recording ───────────────────────────────────────────────────

def on_submission(application_id) -> AutomatedAssessment | None:
    """Record the route for one submission, assess it when routed, approve only in Live."""
    from applications.models import FinancingApplication

    with transaction.atomic():
        control = AutomationControl.current(lock=True)  # serialises limit checks between submissions
        app = FinancingApplication.objects.select_for_update().filter(pk=application_id).first()
        if app is None or app.status != "pending_review" or app.submitted_at is None or not app.application_number:
            return None
        submission = app.submitted_at.isoformat()[:40]
        if AutomatedAssessment.objects.filter(application=app, submission=submission).exists():
            return None

        bucket = bucket_for(app)
        policy = current_policy()
        record = AutomatedAssessment(application=app, submission=submission, mode=control.mode, bucket=bucket,
                                     routing_percent=control.routing_percent, amount=app.calculated_total_loan or ZERO)
        if control.mode == AutomationControl.MANUAL:
            record.result, record.reason = AutomatedAssessment.NOT_ASSESSED, "Automation is set to manual."
        elif control.paused:
            record.result, record.reason = AutomatedAssessment.NOT_ASSESSED, "Automation is paused."
        elif bucket >= control.routing_percent:
            record.result, record.reason = AutomatedAssessment.NOT_ASSESSED, "Outside the automatic share."
        elif policy is None:
            record.automatic_route = True
            record.result, record.reason = AutomatedAssessment.REFER, "No credit policy is published."
        else:
            record.automatic_route, record.policy = True, policy
            record.checks = assess(app, policy)
            failed = [c["label"] for c in record.checks if not c["passed"]]
            record.result = AutomatedAssessment.REFER if failed else AutomatedAssessment.MEETS
            record.reason = ("Needs a person: " + ", ".join(failed) if failed else "Every policy check passed.")[:255]
            if not failed and control.mode == AutomationControl.LIVE:
                stop = live_blockers(control) or _limit_reached(control, record.amount)
                if stop:
                    record.reason = ("Meets policy, sent to a person: " + stop[0])[:255]
                else:
                    record.approved_automatically = True
        record.save()
        if record.approved_automatically:
            _approve(app, record)
    return record


def _limit_reached(control: AutomationControl, amount: Decimal) -> list[str]:
    from portal.models import PaymentContract

    start = timezone.localtime().replace(hour=0, minute=0, second=0, microsecond=0)
    done = AutomatedAssessment.objects.filter(approved_automatically=True)
    today = done.filter(created_at__gte=start)
    if today.count() + 1 > control.daily_approval_limit:
        return ["today's number of automatic approvals is reached."]
    if (today.aggregate(t=Sum("amount"))["t"] or ZERO) + amount > control.daily_value_limit:
        return ["today's value of automatic approvals is reached."]
    owed = sum((Decimal(c.remaining_amount or 0) for c in PaymentContract.objects.filter(
        status__in=OPEN_CONTRACTS, source_application__automated_assessments__approved_automatically=True).distinct()), ZERO)
    waiting = done.filter(application__status="approved", application__payment_contract__isnull=True).aggregate(t=Sum("amount"))["t"] or ZERO
    if owed + waiting + amount > control.portfolio_limit:
        return ["the limit for all open automatic contracts is reached."]
    return []


def _approve(app, record: AutomatedAssessment) -> None:
    """Approve with no reviewer named: no person made this decision."""
    from commissions.services import process_application_approval
    from core.models import AuditLog

    app.status = app.review_status = "approved"
    app.reviewed_by, app.reviewed_at = None, timezone.now()
    app.save(update_fields=["status", "review_status", "reviewed_by", "reviewed_at"])
    process_application_approval(app, approved_by=None)
    AuditLog.objects.create(user=None, action="credit_automatic_approval", object_type="FinancingApplication",
                            object_id=str(app.pk), detail={"policy": record.policy.version, "assessment": record.pk})


def submission_saved(application) -> None:
    """Called after a submission is committed. A failure here only means a person decides, as always."""
    try:
        on_submission(application.pk)
    except IntegrityError:
        pass  # the same submission was recorded by a parallel request
    except Exception:
        logger.exception("credit_automation_failed application=%s", application.pk)


# ── HQ changes ──────────────────────────────────────────────────────────────

@transaction.atomic
def change_control(user, what: str, reason: str = "", **values) -> AutomationControl:
    control = AutomationControl.current(lock=True)
    before = control.snapshot()
    for name, value in values.items():
        setattr(control, name, value)
    control.full_clean(exclude=["updated_by"])
    if control.mode == AutomationControl.LIVE and before["mode"] != AutomationControl.LIVE:
        blockers = live_blockers(control)
        if blockers:
            raise ValueError("Live cannot be switched on. " + " ".join(blockers))
    control.updated_by = user
    control.save()
    if control.snapshot() != before:
        AutomationChange.objects.create(changed_by=user, what=what, reason=reason, before=before, after=control.snapshot())
    return control


@transaction.atomic
def new_draft(user) -> CreditPolicy:
    draft = CreditPolicy.objects.filter(status=CreditPolicy.DRAFT).first()
    if draft:
        return draft
    latest, published = CreditPolicy.objects.order_by("-version").first(), current_policy()
    draft = CreditPolicy(version=(latest.version + 1) if latest else 1, created_by=user)
    if published:
        for f in ("income_basis", *CreditPolicy.LIMITS):
            setattr(draft, f, getattr(published, f))
    draft.save()
    if published:
        draft.eligible_brands.set(published.eligible_brands.all())
    return draft


@transaction.atomic
def publish(draft: CreditPolicy, user, reason: str) -> CreditPolicy:
    draft = CreditPolicy.objects.select_for_update().get(pk=draft.pk)
    if draft.status != CreditPolicy.DRAFT:
        raise ValueError("Only a draft can be published.")
    if draft.missing():
        raise ValueError("Set these first: " + ", ".join(draft.missing()) + ".")
    if not reason:
        raise ValueError("Say why this policy is changing.")
    previous = current_policy()
    CreditPolicy.objects.filter(status=CreditPolicy.PUBLISHED).update(status=CreditPolicy.RETIRED)
    draft.status, draft.published_at, draft.published_by, draft.note = CreditPolicy.PUBLISHED, timezone.now(), user, reason
    draft.save()
    AutomationChange.objects.create(changed_by=user, what=f"Published credit policy v{draft.version}", reason=reason,
                                    before={"policy": previous.version if previous else None}, after={"policy": draft.version})
    return draft


# ── figures ─────────────────────────────────────────────────────────────────

def performance() -> dict:
    """Automatic route beside manual route, from what people really decided."""
    out = {}
    records = list(AutomatedAssessment.objects.select_related("application").order_by("application_id", "-created_at"))
    latest = {}
    for r in records:
        latest.setdefault(r.application_id, r)
    for name, auto in (("automatic", True), ("manual", False)):
        rows = [r for r in latest.values() if r.automatic_route is auto]
        decided = [r for r in rows if r.application.reviewed_at and r.application.status != "pending_review"]
        rejected = sum(r.application.status == "rejected" for r in decided)
        approved = sum(r.application.status in ("approved", "contract_complete", "completed", "active_contract", "device_locked",
                                                "approved_pending_device_lock") for r in decided)
        waits = sorted((r.application.reviewed_at - r.application.submitted_at).total_seconds() / 60
                       for r in decided if r.application.submitted_at and r.application.reviewed_at >= r.application.submitted_at)
        out[name] = {"cases": len(rows), "decided": len(decided), "approved": approved, "rejected": rejected,
                     "approval_rate": round(approved * 100 / len(decided)) if decided else None,
                     "median_minutes": round(waits[len(waits) // 2]) if waits else None}
    shadow = [r for r in latest.values() if r.mode == AutomationControl.SHADOW and r.result != AutomatedAssessment.NOT_ASSESSED
              and r.application.status in ("approved", "contract_complete", "completed", "rejected")]
    out["agreed"] = sum((r.result == AutomatedAssessment.MEETS) == (r.application.status != "rejected") for r in shadow)
    out["compared"] = len(shadow)
    routed = out["automatic"]["cases"]
    out["observed_percent"] = round(routed * 100 / len(latest)) if latest else None
    out["total"] = len(latest)
    out["mature"] = min(out["automatic"]["decided"], out["manual"]["decided"]) >= MIN_COMPARABLE
    out["needed"] = MIN_COMPARABLE
    return out
