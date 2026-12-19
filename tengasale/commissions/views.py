"""Commission pages: "How you earn" for merchants and underwriters, and HQ plans and ledger.

People only ever see their own entries. HQ pages are guarded by HQ access and
the role guard (payouts module); changing money records needs a recent
password check, a reason, and is logged.
"""
from __future__ import annotations

import csv
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Sum
from django.http import HttpResponse, HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.text import slugify
from django.views.decorators.cache import never_cache

from accounts.decorators import hq_required
from accounts.mfa_views import recent_auth_required
from earnings.security import earnings_lock_required

from . import engine
from .plan_models import CommissionEntry, CommissionPlan, CommissionRule


def _audit(request, action, obj, **detail):
    from accounts.login_security import client_ip
    from core.models import AuditLog

    AuditLog.objects.create(user=request.user, action=action, object_type=type(obj).__name__, object_id=str(obj.pk),
                            reason=detail.pop("reason", ""), detail=detail, ip_address=client_ip(request))


def _dec(raw, label, allow_blank=False):
    raw = (raw or "").replace(",", "").strip()
    if not raw:
        if allow_blank:
            return None
        raise ValueError(f"{label} is required.")
    try:
        return Decimal(raw)
    except InvalidOperation:
        raise ValueError(f"{label} must be a number.")


# ── How you earn ────────────────────────────────────────────────────────────

def _earner(request):
    btype = engine.plan_type_for_user(request.user)
    return btype


@never_cache
@login_required
@earnings_lock_required
def how_you_earn(request):
    btype = _earner(request)
    if btype is None:
        return HttpResponseForbidden("How you earn is for merchants and underwriters.")
    plan = engine.plan_for(request.user, btype)
    engine.refresh_statuses(CommissionEntry.objects.filter(beneficiary=request.user))
    entries = CommissionEntry.objects.filter(beneficiary=request.user).select_related("contract", "plan")
    status = request.GET.get("status", "")
    if status in dict(CommissionEntry.STATUS_CHOICES):
        entries = entries.filter(status=status)
    page = Paginator(entries, 25).get_page(request.GET.get("page"))
    rows = [{"e": e, "why": engine.explain(e)} for e in page]
    totals = engine.summary(request.user)
    past_plans = CommissionPlan.objects.filter(entries__beneficiary=request.user).exclude(pk=getattr(plan, "pk", None)).distinct()
    return render(request, "commissions/how_you_earn.html", {
        "plan": plan, "rules": [(r, engine.describe_rule(r), engine.payable_words(r)) for r in (plan.rules.all() if plan else [])],
        "totals": totals, "rows": rows, "page": page, "status": status, "statuses": CommissionEntry.STATUS_CHOICES,
        "next_payout": engine.next_payout_date(plan), "past_plans": past_plans,
        "has_entries": CommissionEntry.objects.filter(beneficiary=request.user).exists(),
    })


@never_cache
@login_required
@earnings_lock_required
def how_you_earn_statement(request):
    if _earner(request) is None:
        return HttpResponseForbidden()
    response = HttpResponse(content_type="text/csv")
    response["Content-Disposition"] = f'attachment; filename="tenga-commission-statement-{timezone.localdate():%Y%m%d}.csv"'
    writer = csv.writer(response)
    writer.writerow(["Date", "Contract", "Device", "Type", "Plan", "Plan version", "Amount (MWK)", "Status",
                     "Paid on", "Payment reference", "Why"])
    for e in CommissionEntry.objects.filter(beneficiary=request.user).select_related("contract").order_by("event_at"):
        writer.writerow([timezone.localtime(e.event_at).strftime("%Y-%m-%d"), getattr(e.contract, "contract_number", ""),
                         getattr(e.contract, "device_model", ""), e.get_kind_display(), e.terms.get("plan", ""),
                         e.plan_version or "", f"{e.amount:.2f}", e.get_status_display(),
                         timezone.localtime(e.paid_at).strftime("%Y-%m-%d") if e.paid_at else "", e.payment_reference,
                         engine.explain(e)])
    return response


# ── HQ: plans ───────────────────────────────────────────────────────────────

@never_cache
@hq_required
def hq_commission_plans(request):
    User = get_user_model()
    if request.method == "POST":
        name = (request.POST.get("name") or "").strip()
        btype = request.POST.get("beneficiary_type")
        if not name or btype not in dict(CommissionPlan.LIVE_TYPES):
            messages.error(request, "Give the plan a name and choose who it is for.")
            return redirect("hq_commission_plans")
        person = None
        if request.POST.get("beneficiary"):
            person = get_object_or_404(User, pk=request.POST["beneficiary"], is_active=True)
        code = slugify(f"{btype}-{name}")[:50] or "plan"
        if CommissionPlan.objects.filter(code=code).exists():
            code = f"{code}-{CommissionPlan.objects.count() + 1}"
        plan = CommissionPlan.objects.create(code=code, name=name[:120], beneficiary_type=btype, beneficiary=person,
                                             created_by=request.user)
        _audit(request, "commission_plan_created", plan, name=plan.name)
        messages.success(request, "Draft created. Add its rules, check the preview, then publish.")
        return redirect("hq_commission_plan", plan.pk)
    plans = CommissionPlan.objects.select_related("beneficiary").prefetch_related("rules")
    groups = []
    for btype, label in CommissionPlan.LIVE_TYPES:
        items = [p for p in plans if p.beneficiary_type == btype]
        groups.append((label, items))
    return render(request, "commissions/hq_plans.html", {
        "hq_section": "finance", "groups": groups, "types": CommissionPlan.LIVE_TYPES,
        "people": User.objects.filter(is_active=True, profile__role__in=["merchant", "underwriter"]).order_by("username"),
        "liability": engine.money(CommissionEntry.objects.filter(status__in=[
            CommissionEntry.STATUS_PENDING, CommissionEntry.STATUS_EARNED, CommissionEntry.STATUS_PAYABLE]).aggregate(t=Sum("amount"))["t"]),
        "payable": engine.money(CommissionEntry.objects.filter(status=CommissionEntry.STATUS_PAYABLE).aggregate(t=Sum("amount"))["t"]),
    })


@never_cache
@hq_required
@recent_auth_required
def hq_commission_plan(request, plan_id):
    plan = get_object_or_404(CommissionPlan.objects.select_related("beneficiary", "created_by", "published_by"), pk=plan_id)
    if request.method == "POST":
        try:
            _plan_action(request, plan)
        except ValueError as error:
            messages.error(request, str(error))
        except Exception as error:  # validation errors from models
            messages.error(request, "; ".join(getattr(error, "messages", [str(error)])))
        if request.POST.get("action") == "delete_draft" and plan.pk is None:
            return redirect("hq_commission_plans")
        return redirect("hq_commission_plan", (getattr(request, "_new_plan", None) or plan).pk)
    preview = None
    if request.GET.get("price"):
        try:
            preview = engine.preview(plan, _dec(request.GET.get("price"), "Price"), _dec(request.GET.get("deposit") or "0", "Deposit"),
                                     _dec(request.GET.get("total"), "Contract value"), request.GET.get("product", ""))
        except ValueError as error:
            messages.error(request, str(error))
    versions = CommissionPlan.objects.filter(code=plan.code).order_by("-version")
    return render(request, "commissions/hq_plan.html", {
        "hq_section": "finance", "plan": plan, "versions": versions, "preview": preview, "q": request.GET,
        "rules": [(r, engine.describe_rule(r), engine.payable_words(r)) for r in plan.rules.all()],
        "events": CommissionRule.LIVE_EVENTS, "methods": CommissionRule.METHOD_CHOICES, "bases": CommissionRule.BASIS_CHOICES,
        "schedules": CommissionPlan.SCHEDULE_CHOICES, "entry_count": plan.entries.count(),
    })


def _plan_action(request, plan):
    action = request.POST.get("action")
    if action == "new_version":
        if CommissionPlan.objects.filter(code=plan.code, status=CommissionPlan.STATUS_DRAFT).exists():
            raise ValueError("There is already a draft of this plan. Finish or delete that one first.")
        draft = engine.new_version(plan, request.user)
        request._new_plan = draft
        _audit(request, "commission_plan_new_version", draft, from_version=plan.version)
        messages.success(request, f"Draft version {draft.version} created. The published version keeps applying until you publish this one.")
        return
    if not plan.is_editable:
        raise ValueError("A published plan cannot be edited. Make a new version.")
    if action == "settings":
        plan.name = (request.POST.get("name") or plan.name).strip()[:120]
        plan.effective_from = request.POST.get("effective_from") or plan.effective_from
        plan.effective_to = request.POST.get("effective_to") or None
        if request.POST.get("payout_schedule") in dict(CommissionPlan.SCHEDULE_CHOICES):
            plan.payout_schedule = request.POST["payout_schedule"]
        plan.payout_day = int(request.POST.get("payout_day") or plan.payout_day)
        plan.notes = (request.POST.get("notes") or "").strip()
        plan.full_clean()
        plan.save()
        messages.success(request, "Plan details saved.")
    elif action == "add_rule":
        rule = CommissionRule(
            plan=plan, event=request.POST.get("event"), method=request.POST.get("method"),
            fixed_amount=_dec(request.POST.get("fixed_amount"), "Amount", True) or Decimal(0),
            percent=_dec(request.POST.get("percent"), "Percentage", True) or Decimal(0),
            basis=request.POST.get("basis", "") if request.POST.get("method") == CommissionRule.METHOD_PERCENT else "",
            product_contains=(request.POST.get("product_contains") or "").strip()[:120],
            deposit_min_percent=_dec(request.POST.get("deposit_min_percent"), "Minimum deposit", True),
            deposit_max_percent=_dec(request.POST.get("deposit_max_percent"), "Maximum deposit", True),
            milestone_percent=_dec(request.POST.get("milestone_percent"), "Milestone", True),
            vesting_days=int(request.POST.get("vesting_days") or 0),
            payable_min_paid_percent=_dec(request.POST.get("payable_min_paid_percent"), "Payable after", True),
            order=plan.rules.count())
        rule.full_clean()
        rule.save()
        messages.success(request, "Rule added.")
    elif action == "delete_rule":
        plan.rules.filter(pk=request.POST.get("rule")).delete()
        messages.success(request, "Rule removed.")
    elif action == "publish":
        if plan.created_by_id == request.user.pk and not request.user.is_superuser:
            raise ValueError("Someone other than the plan's author must publish it.")
        engine.publish(plan, request.user)
        _audit(request, "commission_plan_published", plan, version=plan.version,
               rules=[engine.describe_rule(r) for r in plan.rules.all()])
        messages.success(request, f"Published. It applies to applications approved from {plan.effective_from:%d %b %Y}. Earlier earnings are unchanged.")
    elif action == "delete_draft":
        if plan.entries.exists():
            raise ValueError("This draft has entries and cannot be deleted.")
        _audit(request, "commission_plan_draft_deleted", plan, name=plan.name)
        plan.delete()
        messages.success(request, "Draft deleted.")


# ── HQ: ledger ──────────────────────────────────────────────────────────────

@never_cache
@hq_required
@recent_auth_required
def hq_commission_entries(request):
    User = get_user_model()
    if request.method == "POST":
        try:
            _entry_action(request)
        except ValueError as error:
            messages.error(request, str(error))
        return redirect(request.get_full_path())
    engine.refresh_once_a_day()
    entries = CommissionEntry.objects.select_related("beneficiary", "contract", "plan", "created_by").prefetch_related(
        "changes__changed_by")
    status = request.GET.get("status", "")
    if status in dict(CommissionEntry.STATUS_CHOICES):
        entries = entries.filter(status=status)
    who = request.GET.get("who", "")
    if who.isdigit():
        entries = entries.filter(beneficiary_id=int(who))
    page = Paginator(entries, 30).get_page(request.GET.get("page"))
    return render(request, "commissions/hq_entries.html", {
        "hq_section": "finance", "page": page, "rows": [{"e": e, "why": engine.explain(e)} for e in page],
        "status": status, "statuses": CommissionEntry.STATUS_CHOICES, "who": who,
        "earners": User.objects.filter(commission_entries__isnull=False).distinct().order_by("username"),
    })


def _entry_action(request):
    action = request.POST.get("action")
    reason = (request.POST.get("reason") or "").strip()
    reference = (request.POST.get("reference") or "").strip()
    if action == "adjust":
        person = get_object_or_404(get_user_model(), pk=request.POST.get("beneficiary"))
        original = None
        if request.POST.get("entry"):
            original = get_object_or_404(CommissionEntry, pk=request.POST["entry"])
            person = original.beneficiary
        entry = engine.adjust(person, _dec(request.POST.get("amount"), "Amount"), reason, request.user, reference, adjusts=original)
        _audit(request, "commission_adjusted", entry, reason=reason, amount=str(entry.amount), reference=reference,
               adjusts=getattr(original, "pk", None), beneficiary=person.get_username())
        messages.success(request, "Adjustment recorded. The original entry is unchanged.")
        return
    entry = get_object_or_404(CommissionEntry, pk=request.POST.get("entry"))
    before = entry.status
    if action == "reverse":
        rev = engine.reverse(entry, reason, request.user, reference)
        _audit(request, "commission_reversed", entry, reason=reason, reversal=rev.pk, amount=str(entry.amount))
        messages.success(request, "Reversal recorded.")
        return
    target = {"hold": CommissionEntry.STATUS_ON_HOLD, "release": CommissionEntry.STATUS_PENDING,
              "paid": CommissionEntry.STATUS_PAID}.get(action)
    if not target:
        raise ValueError("Unknown action.")
    engine.set_status(entry, target, by=request.user, reason=reason, reference=reference)
    if target == CommissionEntry.STATUS_PENDING:
        engine.refresh_statuses(CommissionEntry.objects.filter(pk=entry.pk))
    _audit(request, "commission_status_changed", entry, reason=reason, before=before, after=target, reference=reference)
    messages.success(request, f"Marked {dict(CommissionEntry.STATUS_CHOICES)[target].lower()}.")
