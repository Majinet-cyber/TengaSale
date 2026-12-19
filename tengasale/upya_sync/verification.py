"""Prove, with real read-only calls, what Tenga can read from Upya."""
from __future__ import annotations

from .client import UpyaAuthError, UpyaError, UpyaManageClient, UpyaNotConfigured
from .models import UpyaConnectionCheck

REQUIRED = ("contracts", "assets", "payments")      # the sync cannot work without these
OPTIONAL = ("clients", "products", "deals", "agents", "schedules", "commissions")
LABELS = {
    "contracts": "Contracts", "assets": "Devices", "payments": "Payments", "clients": "Customers",
    "products": "Products", "deals": "Deals", "agents": "Agents", "schedules": "Schedules", "commissions": "Commissions",
}


COUNTABLE = {"contracts", "assets", "payments", "clients"}  # the rest have no /count endpoint in Upya's API


def _total(client, name: str) -> int:
    if name in COUNTABLE:
        return client.count(name)
    return client.search_page(name, per_page=1).total  # only the paging total is kept


def _code(exc: UpyaError) -> str:
    if isinstance(exc, UpyaNotConfigured):
        return "NOT_CONFIGURED"
    return exc.code or ("UNREACHABLE" if exc.status is None else f"HTTP_{exc.status}")


def run_check(*, trigger: str = "command", user=None, client: UpyaManageClient | None = None) -> UpyaConnectionCheck:
    client = client or UpyaManageClient(max_retries=1)
    results: dict[str, dict] = {}
    stop = None
    for name in REQUIRED + OPTIONAL:
        if stop:  # refused sign-in or no connection: asking again cannot help, and repeated refusals may lock the account
            results[name] = {"ok": False, "code": stop, "message": "Not asked: the first request already failed."}
            continue
        try:
            results[name] = {"ok": True, "count": _total(client, name)}
        except UpyaError as exc:
            code = _code(exc)
            results[name] = {"ok": False, "code": code, "message": str(exc), "request_id": exc.request_id}
            refused_sign_in = isinstance(exc, UpyaAuthError) and exc.status == 401
            if refused_sign_in or code in ("NOT_CONFIGURED", "UNREACHABLE"):
                stop = code
    return UpyaConnectionCheck.objects.create(
        trigger=trigger, checked_by=user, results=results, ok=all(results[n]["ok"] for n in REQUIRED))


def latest_check() -> UpyaConnectionCheck | None:
    return UpyaConnectionCheck.objects.first()


def rows(check: UpyaConnectionCheck | None) -> list[dict]:
    if check is None:
        return []
    return [{"key": k, "label": LABELS[k], "required": k in REQUIRED, **check.results[k]}
            for k in REQUIRED + OPTIONAL if k in check.results]
