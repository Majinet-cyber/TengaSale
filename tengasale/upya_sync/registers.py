"""HQ's contract and phone lists, read only from the Upya copy.

Nothing here is calculated from Tenga's own ledger. Contracts marked Test are
listed only when asked for and never counted.
"""
from __future__ import annotations

import csv
from datetime import timedelta
from decimal import Decimal

from django.core.paginator import Paginator
from django.db.models import Count, Min, Q, Sum
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, render
from django.utils import timezone

from . import reporting
from .models import UpyaAsset, UpyaContract, UpyaOutboxItem, UpyaPayment, UpyaRecord, UpyaSchedule
from .services import freshness, refresh_if_due

ZERO = Decimal("0")
CONTRACT_FILTERS = [("open", "Open"), ("behind", "Behind"), ("locked", "Locked"), ("paid", "Paid off"),
                    ("unsigned", "Not signed"), ("closed", "Cancelled"), ("review", "To review"), ("test", "Test")]
DEVICE_FILTERS = [("", "All"), ("customer", "With customers"), ("stock", "In stock"), ("locked", "Locked"), ("other", "Other")]


# ── lateness ─────────────────────────────────────────────────────────────────

def arrears(numbers=None, now=None) -> dict[str, dict]:
    """Per contract: money Upya still lists as missing on due dates that have passed, and how old the oldest is.

    A contract without due dates in Upya is not in the result: its lateness is unknown, not zero.
    """
    today = timezone.localdate(now or timezone.now())
    rows = UpyaSchedule.objects.filter(cancelled=False)
    if numbers is not None:
        rows = rows.filter(contract_number__in=numbers)
    past = Q(due_at__lt=reporting.day_start(today), missing_amount__gt=0)
    out = {}
    for r in rows.values("contract_number").annotate(missing=Sum("missing_amount", filter=past), since=Min("due_at", filter=past), dates=Count("id")):
        days = (today - timezone.localtime(r["since"]).date()).days if r["since"] else 0
        out[r["contract_number"]] = {"missing": r["missing"] or ZERO, "days": days, "dates": r["dates"]}
    return out


def credit_quality(now=None) -> dict:
    """Open balances by the age of the oldest missed payment. Contracts without due dates stay in their own line."""
    live = list(reporting.contracts().filter(status__in=reporting.OPEN).values_list("contract_number", "remaining_debt"))
    late = arrears([n for n, _ in live], now)
    bands = [("On time", 0, 0), ("1 to 30 days behind", 1, 30), ("31 to 90 days behind", 31, 90), ("More than 90 days behind", 91, 10 ** 6)]
    rows = [{"label": label, "contracts": 0, "debt": ZERO} for label, _a, _b in bands] + [
        {"label": "No due dates in Upya", "contracts": 0, "debt": ZERO}]
    for number, debt in live:
        info = late.get(number)
        i = len(bands) if info is None else next(k for k, (_l, a, b) in enumerate(bands) if a <= info["days"] <= b)
        rows[i]["contracts"] += 1
        rows[i]["debt"] += debt or ZERO
    total = sum((r["debt"] for r in rows), ZERO)
    for r in rows:
        r["share"] = (r["debt"] * 100 / total).quantize(Decimal("0.1")) if total else None
    return {"rows": rows, "total": total, "missing": sum((i["missing"] for i in late.values()), ZERO),
            "behind": sum(1 for i in late.values() if i["days"] > 0)}


# ── contracts ────────────────────────────────────────────────────────────────

def _state(c) -> tuple[str, str]:
    """Words and colour for one contract. Upya reports an unsigned contract as LOCKED; that is not a locked phone."""
    if c.onboarding_status in reporting.NOT_SIGNED:
        return ("Approved, not signed" if c.onboarding_status == "Approved" else c.onboarding_status), "draft"
    return {"ENABLED": ("On", "paid"), "LOCKED": ("Locked", "reversed"), "PAIDOFF": ("Paid off", "retired"),
            "CANCELLED": ("Cancelled", "retired")}.get(c.status, (c.status.title() or "Unknown", "draft"))


def _select(show: str, query: str):
    present = UpyaContract.objects.filter(missing_since__isnull=True)
    if show == "test":
        rows = present.filter(review=UpyaContract.REVIEW_TEST)
    elif show == "review":
        rows = present.filter(review="")
    elif show == "unsigned":
        rows = reporting.pipeline()
    elif show == "closed":
        rows = reporting.reviewed().filter(Q(status="CANCELLED") | Q(onboarding_status__in=("Rejected", "Cancelled")))
    elif show == "paid":
        rows = reporting.contracts().filter(status="PAIDOFF")
    elif show == "locked":
        rows = reporting.contracts().filter(status="LOCKED")
    else:
        rows = reporting.contracts().filter(status__in=reporting.OPEN)
    if query:
        phones = UpyaAsset.objects.filter(Q(serial_number__icontains=query) | Q(imei2__icontains=query)).exclude(contract_number="")
        clients = UpyaRecord.objects.filter(kind="clients", details__mobile__icontains=query.lstrip("+0").removeprefix("265"))
        rows = rows.filter(Q(contract_number__icontains=query) | Q(client_name__icontains=query) | Q(payg_number__icontains=query)
                           | Q(agent_name__icontains=query) | Q(contract_number__in=phones.values("contract_number"))
                           | Q(client_number__in=clients.values("number")))
    return rows.order_by("-signing_date", "-contract_number")


def _decorate(rows) -> list:
    late = arrears([c.contract_number for c in rows])
    for c in rows:
        c.state, c.tone = _state(c)
        c.late = late.get(c.contract_number)
    return rows


def contract_list(request):
    refresh_if_due()
    query = request.GET.get("q", "").strip()[:60]
    cover = reporting.coverage()
    show = request.GET.get("show", "")
    if show not in dict(CONTRACT_FILTERS):
        show = "open" if cover["real"] else "review"
    rows = _select(show, query)
    if show == "behind":
        behind = [n for n, i in arrears().items() if i["days"] > 0]
        rows = rows.filter(contract_number__in=behind)
    page = Paginator(rows, 25).get_page(request.GET.get("page"))
    _decorate(page.object_list)
    return render(request, "upya_sync/contracts.html", {
        "page_heading": "Contracts", "page": page, "show": show, "query": query, "filters": CONTRACT_FILTERS, "cover": cover,
        "now": reporting.portfolio_now(), "quality": credit_quality(), "fresh": freshness()})


def contract_detail(request, number):
    c = get_object_or_404(UpyaContract, contract_number=number)
    _decorate([c])
    payments = list(UpyaPayment.objects.filter(contract=c, missing_since__isnull=True).order_by("-paid_at"))
    for p in payments:
        p.counted = p.status in UpyaPayment.CONFIRMED_STATUSES
    today = reporting.day_start(timezone.localdate())
    due = list(UpyaSchedule.objects.filter(contract_number=number, cancelled=False).order_by("due_at")[:60])
    for d in due:
        d.state = "Paid" if d.paid or (d.missing_amount is not None and d.missing_amount <= 0) else (
            "Behind" if d.due_at and d.due_at < today else "Due")
    from applications.models import FinancingApplication

    return render(request, "upya_sync/contract.html", {
        "page_heading": c.client_name or c.contract_number, "c": c, "payments": payments, "due": due,
        "phones": UpyaAsset.objects.filter(contract_number=number),
        "client": UpyaRecord.objects.filter(kind="clients", number=c.client_number).first() if c.client_number else None,
        "application": FinancingApplication.objects.filter(upya_contract_number=number).first(), "fresh": freshness()})


COLUMNS = ["Contract", "Customer", "Phone", "Deal", "Sold by", "Signed", "Status", "Total", "Paid", "Still owed", "Missing now", "Days behind"]


def _table(rows):
    for c in _decorate(list(rows)):
        yield [c.contract_number, c.client_name, c.product_name, c.deal_name, c.agent_name,
               timezone.localtime(c.signing_date).strftime("%Y-%m-%d") if c.signing_date else "", c.state,
               c.total_cost, c.total_paid, c.remaining_debt,
               c.late["missing"] if c.late else "", c.late["days"] if c.late else ""]


def _safe(value):
    """A name that starts like a formula must not run when the file is opened in a spreadsheet."""
    text = "" if value is None else str(value)
    return "'" + text if text[:1] in ("=", "+", "@", "\t", "\r") or (text[:1] == "-" and not text[1:2].isdigit()) else text


def contract_export(request, kind="csv"):
    """Real contracts only, unless a filter asks for another list."""
    show = request.GET.get("show", "")
    rows = _select(show, "") if show in dict(CONTRACT_FILTERS) else reporting.reviewed().order_by("-signing_date")
    day = timezone.localdate().isoformat()
    excel = kind == "xls"
    response = HttpResponse(content_type="application/vnd.ms-excel" if excel else "text/csv")
    response["Content-Disposition"] = f'attachment; filename="tenga-contracts-{day}.{"xls" if excel else "csv"}"'
    out = csv.writer(response, delimiter="\t" if excel else ",")
    out.writerow(COLUMNS)
    for row in _table(rows):
        out.writerow([_safe(v) for v in row])
    return response


def report(request):
    """The portfolio report for banks and investors: totals only, no customer is named."""
    months = []
    start = reporting.day_start(timezone.localdate().replace(day=1))
    for _ in range(6):
        end = reporting.day_start((timezone.localtime(start).date() + timedelta(days=32)).replace(day=1))
        months.append({"month": timezone.localtime(start).date(), **reporting.collected_between(start, end)})
        start = reporting.day_start((timezone.localtime(start).date() - timedelta(days=1)).replace(day=1))
    top = max((m["total"] for m in months), default=ZERO)
    for m in months:
        m["width"] = int(m["total"] * 100 / top) if top else 0
    return render(request, "upya_sync/report.html", {
        "page_heading": "Portfolio report", "now": reporting.portfolio_now(), "quality": credit_quality(), "months": months,
        "cover": reporting.coverage(), "fresh": freshness(), "growth": reporting.change_since(30), "definitions": reporting.DEFINITIONS,
        "differences": len(reporting.differences())})


# ── phones ───────────────────────────────────────────────────────────────────

def _phones() -> list[UpyaAsset]:
    """Every phone in Upya with its name and the contract it is on. Phones on Test contracts are marked."""
    names = dict(UpyaRecord.objects.filter(kind="products").values_list("number", "name"))
    contracts = {c.contract_number: c for c in UpyaContract.objects.filter(missing_since__isnull=True)}
    rows = list(UpyaAsset.objects.all())
    for a in rows:
        a.model = a.product_name or names.get(str(((a.raw or {}).get("product") or {}).get("productReference") or ""), "") or "Phone"
        a.contract = contracts.get(a.contract_number)
        a.is_test = bool(a.contract and a.contract.review == UpyaContract.REVIEW_TEST)
        a.locked = bool(a.contract and a.contract.status == "LOCKED" and a.contract.onboarding_status not in reporting.NOT_SIGNED)
        status = a.status.upper()
        a.group = "customer" if status == "DEPLOYED" else "stock" if status in ("INSTOCK", "IN_STOCK") else "other"
        a.state, a.tone = (("Locked", "reversed") if a.locked else _state(a.contract) if a.contract and a.group == "customer"
                           else ("In stock", "draft") if a.group == "stock" else (a.status.title() or "Unknown", "draft"))
    return rows


def paytrigger_state() -> dict:
    """What is really true about PayTrigger. Never 'connected' without a verified answer from it."""
    from django.conf import settings

    from core.models import AuditLog
    from paytrigger.client import live_commands, reads_enabled, test_imeis
    from paytrigger.models import PayTriggerCallback, PayTriggerCommand, PayTriggerReconciliationRun

    calls = AuditLog.objects.filter(object_type="Webhook", object_id="paytrigger").order_by("-created_at")[:20]
    heard = next((a for a in calls if (a.detail or {}).get("payload_keys")), None)  # an empty POST says nothing
    key = bool(getattr(settings, "PAYTRIGGER_API_KEY", ""))
    run = PayTriggerReconciliationRun.objects.filter(finished_at__isnull=False).first()
    answered = PayTriggerReconciliationRun.objects.filter(error="", calls_used__gt=0).exists()
    verified = PayTriggerCallback.objects.filter(verified=True).exists()
    if not key:
        text = "Not connected"
    elif not reads_enabled():
        text = "Key added, switched off"
    elif not (answered or verified):
        text = "Switched on, not tested"
    elif live_commands():
        text = "Live"
    else:
        text = "Reading only"
    return {
        "key": key, "heard": heard, "text": text, "enabled": reads_enabled(), "live": live_commands(),
        "answered": answered, "verified": verified, "test_phones": len(test_imeis()), "run": run,
        "issues": list(run.issues.all()[:50]) if run else [],
        "held": PayTriggerCommand.objects.filter(status=PayTriggerCommand.ST_HELD).count(),
        "attention": list(PayTriggerCommand.objects.filter(
            status__in=(PayTriggerCommand.ST_FAILED, PayTriggerCommand.ST_UNKNOWN))[:20]),
        "callbacks": list(PayTriggerCallback.objects.all()[:10]),
    }


def device_list(request, msg=None, msg_type="info"):
    from dashboard.export_utils import dated_filename, export_pdf_response

    refresh_if_due()
    phones = _phones()
    show, query = request.GET.get("show", ""), request.GET.get("search", "").strip()[:60].lower()
    if show not in dict(DEVICE_FILTERS):
        show = ""
    rows = [a for a in phones if (not show or a.group == show or (show == "locked" and a.locked))
            and (not query or query in " ".join([a.serial_number, a.imei2, a.model, a.contract_number,
                                                 a.contract.client_name if a.contract else ""]).lower())]
    rows.sort(key=lambda a: ({"customer": 0, "stock": 1}.get(a.group, 2), a.model, a.serial_number))
    export = request.GET.get("export", "")
    if export in ("csv", "pdf"):
        columns = ["IMEI", "Phone", "State", "Contract", "Customer"]
        data = [[a.serial_number, a.model, a.state + (" (test)" if a.is_test else ""), a.contract_number,
                 a.contract.client_name if a.contract else ""] for a in rows]
        if export == "pdf":
            return export_pdf_response("Phones in Upya", columns, data, filename=dated_filename("devices", "pdf"),
                                       summary=[("Phones", len(data))])
        response = HttpResponse(content_type="text/csv")
        response["Content-Disposition"] = f'attachment; filename="{dated_filename("devices", "csv")}"'
        out = csv.writer(response)
        out.writerow(columns)
        out.writerows([[_safe(v) for v in r] for r in data])
        return response
    counted = [a for a in phones if not a.is_test]
    return render(request, "upya_sync/devices.html", {
        "page_heading": "Devices", "rows": rows, "show": show, "query": request.GET.get("search", "").strip()[:60], "filters": DEVICE_FILTERS,
        "msg": msg, "msg_type": msg_type, "fresh": freshness(), "paytrigger": paytrigger_state(),
        "count": {"customer": sum(a.group == "customer" for a in counted), "stock": sum(a.group == "stock" for a in counted),
                  "locked": sum(a.locked for a in counted), "test": len(phones) - len(counted)},
        "waiting": UpyaOutboxItem.objects.filter(operation=UpyaOutboxItem.OP_CREATE_CONTRACT).exclude(
            status=UpyaOutboxItem.ST_SUCCEEDED).count()})
