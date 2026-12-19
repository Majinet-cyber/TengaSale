"""HQ: credit automation control, credit policy and the decision record."""
from __future__ import annotations

from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.http import HttpResponseForbidden
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache

from accounts import services as s
from accounts.decorators import hq_required
from accounts.mfa_views import recent_auth_required
from accounts.roles import effective_modules, has_job_roles, is_read_only
from deals.models import DeviceBrand

from . import automation
from .credit_models import AutomatedAssessment, AutomationChange, AutomationControl, CreditPolicy

PRESETS = (0, 25, 50, 70, 90, 100)


def may_manage(request) -> bool:
    user = request.user
    if s.is_ceo_or_super_admin(user) or not has_job_roles(user):
        return True
    return s.MODULE_SETTINGS in effective_modules(user, request) and not is_read_only(user, request)


def _audit(request, action, **detail):
    from accounts.login_security import client_ip
    from core.models import AuditLog

    AuditLog.objects.create(user=request.user, action=action, object_type="CreditAutomation", object_id="1",
                            reason=detail.pop("reason", ""), detail=detail, ip_address=client_ip(request))


def _number(raw, label, whole=False):
    raw = (raw or "").replace(",", "").strip()
    if not raw:
        return None
    try:
        value = int(raw) if whole else Decimal(raw)
    except (InvalidOperation, ValueError):
        raise ValueError(f"{label} must be a number.") from None
    if value < 0 or (not whole and not value.is_finite()):
        raise ValueError(f"{label} cannot be negative.")
    return value


def _save_draft(request) -> CreditPolicy:
    draft = automation.new_draft(request.user)
    basis = request.POST.get("income_basis")
    if basis in dict(CreditPolicy.INCOME_CHOICES):
        draft.income_basis = basis
    for field in CreditPolicy.LIMITS:
        label = str(draft._meta.get_field(field).verbose_name)
        setattr(draft, field, _number(request.POST.get(field), label, whole=field == "max_days_late"))
    draft.full_clean(exclude=["created_by", "published_by"])
    draft.save()
    draft.eligible_brands.set(DeviceBrand.objects.filter(pk__in=[b for b in request.POST.getlist("brands") if b.isdigit()]))
    return draft


def _handle(request, action) -> None:
    reason = (request.POST.get("reason") or "").strip()[:255]
    if action in ("route", "limits", "resume", "publish") and not reason:
        raise ValueError("Say why you are making this change.")
    if action == "route":
        mode, percent = request.POST.get("mode"), _number(request.POST.get("percent"), "The automatic share", whole=True)
        if mode not in dict(AutomationControl.MODES) or percent is None or percent > 100:
            raise ValueError("Choose a mode and a share from 0 to 100%.")
        if mode == AutomationControl.LIVE and AutomationControl.current().mode != mode:
            if not request.user.is_superuser:
                raise ValueError("Only a security administrator can switch on live approval.")
            if request.POST.get("confirm") != "APPROVE LIVE":
                raise ValueError("Type APPROVE LIVE to switch on live approval.")
        automation.change_control(request.user, "Changed mode or share", reason, mode=mode, routing_percent=percent)
        messages.success(request, "Saved. It applies from the next submission.")
    elif action == "resume":
        automation.change_control(request.user, "Resumed automation", reason, paused=False)
        messages.success(request, "Automation is running again.")
    elif action == "limits":
        values = {f: _number(request.POST.get(f), str(AutomationControl._meta.get_field(f).verbose_name),
                             whole=f == "daily_approval_limit") for f in AutomationControl.LIMITS}
        control = AutomationControl.current()
        if control.mode == AutomationControl.LIVE and None in values.values():
            raise ValueError("Live approval needs every risk limit. Switch to Shadow before clearing one.")
        automation.change_control(request.user, "Changed risk limits", reason, **values)
        messages.success(request, "Risk limits saved.")
    elif action == "save_policy":
        draft = _save_draft(request)
        messages.success(request, f"Draft v{draft.version} saved. It changes nothing until it is published.")
    elif action == "publish":
        draft = CreditPolicy.objects.filter(status=CreditPolicy.DRAFT).first()
        if draft is None:
            raise ValueError("There is no draft to publish.")
        if draft.created_by_id == request.user.pk and not request.user.is_superuser:
            raise ValueError("Ask a second person to publish the policy you wrote.")
        automation.publish(draft, request.user, reason)
        messages.success(request, f"Credit policy v{draft.version} is published.")
    else:
        raise ValueError("Unknown action.")
    _audit(request, f"credit_automation_{action}", reason=reason)


@recent_auth_required
def _change(request):
    try:
        _handle(request, request.POST.get("action"))
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
    except ValueError as exc:
        messages.error(request, str(exc))
    return redirect("hq_auto_approval")


@never_cache
@hq_required
def credit_automation(request):
    manage = may_manage(request)
    if request.method == "POST":
        if not manage:
            return HttpResponseForbidden("Your role can view credit automation but not change it.")
        if request.POST.get("action") == "pause":  # an emergency stop never waits for a password
            automation.change_control(request.user, "Paused automation", (request.POST.get("reason") or "")[:255], paused=True)
            _audit(request, "credit_automation_pause")
            messages.success(request, "Paused. Every application now goes to a person.")
            return redirect("hq_auto_approval")
        return _change(request)

    control = AutomationControl.current()
    policy = automation.current_policy()
    draft = CreditPolicy.objects.filter(status=CreditPolicy.DRAFT).first()
    editing = draft or policy or CreditPolicy(version=1)
    picked = set(editing.eligible_brands.values_list("pk", flat=True)) if editing.pk else set()
    records = AutomatedAssessment.objects.select_related("application", "policy", "application__reviewed_by")
    page = Paginator(records, 20).get_page(request.GET.get("page"))
    return render(request, "risk/credit_automation.html", {
        "page_heading": "Credit automation", "control": control, "policy": policy, "draft": draft, "manage": manage,
        "presets": PRESETS, "modes": AutomationControl.MODES, "manual_percent": 100 - control.routing_percent,
        "limits": [{"name": f, "label": control._meta.get_field(f).verbose_name, "value": getattr(control, f)} for f in control.LIMITS],
        "policy_fields": [{"name": f, "label": editing._meta.get_field(f).verbose_name, "value": getattr(editing, f)}
                          for f in CreditPolicy.LIMITS],
        "editing": editing, "income_choices": CreditPolicy.INCOME_CHOICES,
        "brands": [{"pk": b.pk, "name": b.name, "on": b.pk in picked} for b in DeviceBrand.objects.order_by("name")],
        "blockers": automation.live_blockers(control), "perf": automation.performance(),
        "page": page, "changes": AutomationChange.objects.select_related("changed_by")[:8],
        "policies": CreditPolicy.objects.select_related("published_by").exclude(status=CreditPolicy.DRAFT)[:8],
    })
