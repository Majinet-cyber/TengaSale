"""HQ Collections: cash by hour, day or month, down to the payments behind each bar. Upya's records only."""
from __future__ import annotations

import csv
from datetime import date, timedelta

from django.core.paginator import Paginator
from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import render
from django.utils import timezone

from . import reporting
from .models import UpyaContract, UpyaPayment
from .registers import ZERO, _safe
from .services import freshness, refresh_if_due

PERIODS = [("today", "Today"), ("7", "7 days"), ("30", "30 days"), ("month", "This month"), ("year", "12 months")]


def _month(value: date, step: int = 0) -> date:
    index = value.year * 12 + value.month - 1 + step
    return date(index // 12, index % 12 + 1, 1)


def _date(text: str) -> date | None:
    try:
        value = date.fromisoformat(text)
    except ValueError:
        return None
    return value if 2000 <= value.year <= 2100 else None


def window(params, today: date) -> dict:
    """The period asked for: its bounds, how it is split into bars, and where each bar leads."""
    start_of = reporting.day_start
    day, month = _date(params.get("day", "")), _date(params.get("month", "") + "-01")
    period = {"1": "today"}.get(params.get("period", ""), params.get("period", ""))
    if day is None and month is None and period not in dict(PERIODS):
        period = "month"
    if day or period == "today":
        day = day or today
        out = {"title": "Today" if day == today else f"{day:%A %d %B %Y}", "start": start_of(day), "end": start_of(day + timedelta(days=1)),
               "step": "hour", "slots": [(h, f"{h:02d}", f"day={day}&hour={h}") for h in range(24)], "query": f"day={day}",
               "back": (f"{day:%B %Y}", f"month={day:%Y-%m}"), "hour": None}
        hour = params.get("hour", "")
        if hour.isdecimal() and int(hour) < 24:
            out["hour"] = int(hour)
            out["narrow"] = (out["start"] + timedelta(hours=int(hour)), out["start"] + timedelta(hours=int(hour) + 1))
            out["query"] += f"&hour={int(hour)}"
        return out
    if period == "year" and not month:
        months = [_month(today, i) for i in range(-11, 1)]
        return {"title": "Last 12 months", "start": start_of(months[0]), "end": start_of(_month(today, 1)), "step": "month",
                "slots": [(m, f"{m:%b}", f"month={m:%Y-%m}") for m in months], "query": "period=year"}
    if period in ("7", "30") and not month:
        first, last, title, query = today - timedelta(days=int(period) - 1), today, f"Last {period} days", f"period={period}"
        back = None
    else:
        first = month or today.replace(day=1)
        last, title, query = _month(first, 1) - timedelta(days=1), f"{first:%B %Y}", f"month={first:%Y-%m}"
        back = ("12 months", "period=year")
    days = [first + timedelta(days=i) for i in range((last - first).days + 1)]
    return {"title": title, "start": start_of(first), "end": start_of(last + timedelta(days=1)), "step": "day", "back": back, "query": query,
            "slots": [(d, str(d.day), f"day={d}") for d in days]}


def _export(kind: str, title: str, rows):
    from dashboard.export_utils import dated_filename, export_pdf_response

    columns = ["Contract", "Customer", "Amount", "Deposit", "Paid by", "Status", "Paid at", "Reference"]
    data = [[p.contract_number, p.contract.client_name if p.contract else "", p.amount, "Yes" if p.is_down_payment else "", p.operator,
             p.status, timezone.localtime(p.paid_at).strftime("%Y-%m-%d %H:%M"), p.transaction_id or p.payment_reference] for p in rows]
    if kind == "pdf":
        return export_pdf_response("Collections", columns, data, filename=dated_filename("payments", "pdf"), filters=[("Period", title)],
                                   summary=[("Payments", len(data)), ("Total MWK", sum((r[2] for r in data), ZERO))], landscape=True)
    response = HttpResponse(content_type="text/csv")
    response["Content-Disposition"] = f'attachment; filename="{dated_filename("payments", "csv")}"'
    out = csv.writer(response)
    out.writerow(columns)
    out.writerows([[_safe(v) for v in r] for r in data])
    return response


def collections(request):
    from accounts.roles import may_open_hq_route

    refresh_if_due()
    now = timezone.now()
    w = window(request.GET, timezone.localdate(now))
    start, end = w.get("narrow") or (w["start"], w["end"])
    uncounted = UpyaPayment.objects.filter(
        Q(contract__review=UpyaContract.REVIEW_REAL) & ~Q(status__in=UpyaPayment.CONFIRMED_STATUSES) | Q(contract__isnull=True),
        paid_at__gte=start, paid_at__lt=end, missing_since__isnull=True)
    other = request.GET.get("show") == "other"
    rows = uncounted if other else reporting.payments().filter(paid_at__gte=start, paid_at__lt=end)
    rows = rows.select_related("contract").order_by("-paid_at", "-pk")
    if request.GET.get("export") in ("csv", "pdf"):
        return _export(request.GET["export"], w["title"], rows)
    totals = reporting.collected_by(w["step"], w["start"], w["end"])
    top = max(totals.values(), default=ZERO)
    bars = [{"label": label, "total": totals.get(key, ZERO), "query": query, "on": w.get("hour") == key and w["step"] == "hour",
             "height": max(2, int(totals[key] * 100 / top)) if top > 0 and totals.get(key, ZERO) > 0 else 0} for key, label, query in w["slots"]]
    compare = reporting.today_against_yesterday(now) if w["title"] == "Today" and not w.get("narrow") else None
    return render(request, "upya_sync/collections.html", {
        "page_heading": "Collections", "w": w, "bars": bars, "periods": PERIODS, "period": request.GET.get("period", ""),
        "total": reporting.collected_between(start, end), "compare": compare, "other": other, "uncounted": uncounted.count(),
        "page": Paginator(rows, 25).get_page(request.GET.get("page")), "cover": reporting.coverage(), "fresh": freshness(),
        "can_open": may_open_hq_route(request.user, "upya_contract /", request)})
