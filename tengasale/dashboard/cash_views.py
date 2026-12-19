"""Stock and cash: money taken out of the collections account, what it bought, and whether it is coming back.

Money in is always Upya's confirmed payments. Money out and the account balance are typed in by HQ.
Nothing here moves money.
"""
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.db import transaction
from django.db.models import F, Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from accounts.decorators import hq_required
from accounts.roles import is_read_only
from upya_sync import reporting

from .models import CashCount, CashOut, CashOutLine

ZERO = Decimal("0")
MOST = Decimal("100000000000")


def _money(text, *, zero=False):
    try:
        value = Decimal(str(text or "").upper().replace("MWK", "").replace(",", "").strip())
    except InvalidOperation:
        return None
    if not value.is_finite() or value > MOST or value < 0 or (value == 0 and not zero) or value != value.quantize(Decimal("0.01")):
        return None
    return value


def _day(text):
    try:
        value = date.fromisoformat(text or "")
    except ValueError:
        return None
    return value if date(2020, 1, 1) <= value <= timezone.localdate() else None


def _kept():
    return CashOut.objects.filter(cancelled_at__isnull=True)


def _taken(**when) -> Decimal:
    return _kept().filter(**when).aggregate(t=Sum(F("amount") - F("returned")))["t"] or ZERO


def _came_in(first: date, last: date) -> Decimal:
    """Upya's confirmed payments from the start of one day to the end of another."""
    return reporting.collected_between(reporting.day_start(first), reporting.day_start(last + timedelta(days=1)))["total"]


def verdict() -> dict:
    """Is the money coming back? Counted from the first withdrawal on record, so both sides cover the same time."""
    first = _kept().order_by("taken_on").values_list("taken_on", flat=True).first()
    if first is None:
        return {"level": "plain", "title": "Not known yet",
                "text": "Record what you took out for stock and this will tell you if it is coming back."}
    came_in, out, now = _came_in(first, timezone.localdate()), _taken(), reporting.portfolio_now()
    gap, owed = came_in - out, now["outstanding"]
    facts = {"since": first, "in": came_in, "out": out, "gap": gap, "owed": owed, "locked_debt": now["locked_debt"]}
    if gap >= 0:
        return {**facts, "level": "ok", "title": "Progressing", "text": "Customers have paid more than you took out."}
    if gap + owed >= 0:
        return {**facts, "level": "warn", "title": "Not back yet",
                "text": "You have taken out more than customers have paid. What they still owe covers it, if they pay."}
    return {**facts, "level": "bad", "title": "Losing", "text": "Even if every customer pays what they owe, you would not get all of it back."}


def account() -> dict | None:
    """What should be in the account, from the last balance someone counted. None until there is a first count."""
    counts = list(CashCount.objects.all()[:2])
    if not counts:
        return None
    last, today = counts[0], timezone.localdate()
    came_in = _came_in(last.day + timedelta(days=1), today) if last.day < today else ZERO
    out = _taken(taken_on__gt=last.day)
    result = {"count": last, "in": came_in, "out": out, "expected": last.balance + came_in - out}
    if len(counts) == 2:
        before = counts[1]
        should = before.balance + _came_in(before.day + timedelta(days=1), last.day) - _taken(
            taken_on__gt=before.day, taken_on__lte=last.day)
        result.update(before=before, should=should, difference=last.balance - should, short=should - last.balance)
    return result


def months(count: int = 6) -> list[dict]:
    today = timezone.localdate()
    index = today.year * 12 + today.month - 1
    firsts = [date(i // 12, i % 12 + 1, 1) for i in range(index - count + 1, index + 2)]
    came_in = reporting.collected_by("month", reporting.day_start(firsts[0]), reporting.day_start(firsts[-1]))
    rows = [{"month": first, "in": came_in.get(first, ZERO), "out": _taken(taken_on__gte=first, taken_on__lt=following)}
            for first, following in zip(firsts, firsts[1:])]
    rows.reverse()
    while rows and not rows[-1]["in"] and not rows[-1]["out"]:
        rows.pop()
    return rows


def phone_names() -> list[str]:
    from upya_sync.models import UpyaContract, UpyaDeal

    return sorted({n for model in (UpyaContract, UpyaDeal) for n in model.objects.values_list("product_name", flat=True).distinct() if n})


def stock() -> list[dict]:
    """Phones bought, phones gone out on signed contracts since the first purchase, and what should be left."""
    bought: dict = {}
    for line in CashOutLine.objects.filter(cash_out__cancelled_at__isnull=True).select_related("cash_out"):
        row = bought.setdefault(line.phone.casefold(), {"phone": line.phone, "bought": 0, "cost": ZERO, "first": line.cash_out.taken_on})
        row["bought"] += line.quantity
        row["cost"] += line.total
        row["first"] = min(row["first"], line.cash_out.taken_on)
    known = {n.casefold() for n in phone_names()}
    for key, row in bought.items():
        row["known"] = key in known
        row["sold"] = reporting.contracts().exclude(status="CANCELLED").filter(
            product_name__iexact=row["phone"], signing_date__gte=reporting.day_start(row["first"])).count()
        row["left"] = row["bought"] - row["sold"]
    return sorted(bought.values(), key=lambda r: r["phone"])


def _log(request, action, row, **detail):
    from core.models import AuditLog

    AuditLog.objects.create(user=request.user, action=action, object_type=type(row).__name__, object_id=str(row.pk), detail=detail)


def _add_lines(request, row) -> str:
    """Save the phones listed in the form. Returns what is wrong, or an empty string."""
    lines = []
    for phone, quantity, cost in zip(*(request.POST.getlist(k) for k in ("phone", "quantity", "unit_cost"))):
        phone, quantity = phone.strip(), quantity.strip()
        if not (phone or quantity or cost.strip()):
            continue
        price = _money(cost)
        if not phone or not (quantity.isascii() and quantity.isdecimal() and 1 <= int(quantity) <= 10000) or price is None:
            return "Each phone needs a name, how many, and the price of one."
        lines.append(CashOutLine(cash_out=row, phone=phone[:160], quantity=int(quantity), unit_cost=price))
    if row.listed + sum((line.total for line in lines), ZERO) > row.spent:
        return "The phones come to more than the money taken out. Check the amount, how many, or the price."
    CashOutLine.objects.bulk_create(lines)
    return ""


def _save_count(request, day):
    balance = _money(request.POST.get("balance"), zero=True)
    if day is None or balance is None:
        messages.error(request, "Enter the balance and a day that is not in the future.")
        return
    old = CashCount.objects.filter(day=day).values_list("balance", flat=True).first()
    row, _ = CashCount.objects.update_or_create(day=day, defaults={"balance": balance, "created_by": request.user})
    _log(request, "cash_counted", row, day=str(day), balance=str(balance), **({"was": str(old)} if old is not None else {}))
    messages.success(request, "Balance saved.")


@hq_required
def stock_cash(request):
    if request.method == "POST":
        day = _day(request.POST.get("day"))
        if request.POST.get("action") == "count":
            _save_count(request, day)
            return redirect("hq_stock_cash")
        amount, purpose = _money(request.POST.get("amount")), request.POST.get("purpose", "")
        problem = "" if day and amount and purpose in dict(CashOut.PURPOSES) else \
            "Enter the amount, what it was for, and a day that is not in the future."
        if not problem:
            with transaction.atomic():
                row = CashOut.objects.create(
                    taken_on=day, amount=amount, purpose=purpose, created_by=request.user,
                    **{k: request.POST.get(k, "").strip()[:n] for k, n in (("supplier", 120), ("reference", 120), ("note", 300))})
                problem = _add_lines(request, row) if purpose == CashOut.STOCK else ""
                if problem:
                    transaction.set_rollback(True)
                else:
                    _log(request, "cash_out_recorded", row, amount=str(amount), purpose=purpose, day=str(day))
        if not problem:
            messages.success(request, "Recorded.")
            return redirect("hq_stock_cash_out", pk=row.pk)
        messages.error(request, problem)
    return render(request, "dashboard/stock_cash.html", {
        "page_heading": "Stock and cash", "v": verdict(), "account": account(), "months": months(), "stock": stock(),
        "rows": CashOut.objects.prefetch_related("lines")[:100], "purposes": CashOut.PURPOSES, "phones": phone_names(),
        "today": timezone.localdate(), "can_edit": not is_read_only(request.user, request),
        "form": request.POST if request.method == "POST" else {}})


@hq_required
def cash_out(request, pk):
    row = get_object_or_404(CashOut.objects.prefetch_related("lines").select_related("created_by", "cancelled_by"), pk=pk)
    if request.method == "POST":
        with transaction.atomic():
            row = CashOut.objects.select_for_update().get(pk=pk)
            action, problem = request.POST.get("action"), ""
            if row.cancelled_at:
                problem = "This record was cancelled."
            elif action == "phones" and row.purpose == CashOut.STOCK:
                problem = _add_lines(request, row)
                if not problem:
                    _log(request, "cash_out_phones_added", row, listed=str(row.listed))
            elif action == "returned":
                value = _money(request.POST.get("returned"), zero=True)
                if value is None or value > row.amount - row.listed:
                    problem = "Enter an amount that is not more than the money left after the phones."
                else:
                    _log(request, "cash_returned", row, was=str(row.returned), now=str(value))
                    row.returned = value
                    row.save(update_fields=["returned"])
            elif action == "cancel":
                reason = request.POST.get("reason", "").strip()[:300]
                if not reason:
                    problem = "Say why this record is wrong."
                else:
                    row.cancelled_at, row.cancelled_by, row.cancel_reason = timezone.now(), request.user, reason
                    row.save(update_fields=["cancelled_at", "cancelled_by", "cancel_reason"])
                    _log(request, "cash_out_cancelled", row, reason=reason)
            else:
                problem = "Nothing was changed."
        if problem:
            messages.error(request, problem)
        else:
            messages.success(request, "Saved.")
        return redirect("hq_stock_cash_out", pk=pk)
    return render(request, "dashboard/stock_cash_out.html", {
        "page_heading": "Money out", "row": row, "phones": phone_names(), "can_edit": not is_read_only(request.user, request)})
